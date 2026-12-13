#!/usr/bin/env python3
"""review-validate: ответ рецензента принимается только структурированным и адресным.

Один контракт на сессию и раннер — `verify-review-v1` (runner-contract/schemas/
verify-review-v1.schema.json): статусы `passed|failed|uncertain|manual`; kind находок —
`mismatch|uncovered_behavior` в `findings`, `scope`/`invariant`/`regression` — в одноимённых
массивах; `schema_version` = `agent-sdlc/verify-review/v1` (нет — подставляется, это
единственное послабление). Рецензент возвращает рядом с markdown fenced-блок ```json.
Новый ответ помечает `invariants_semantics: "confirmed-only"`; без маркера непустой `invariants` сохраняет legacy-блокировку.

  python review-validate.py <корень> <slug> <n> <k> <файл с ответом рецензента>
  (путь ответа — от корня проекта или абсолютный; относительный ищется и от cwd)
  --supersede --reason "<зачем>" — санкционированный пересмотр ответа той же попытки без смены
  вердикта: прежняя квитанция и подтверждённый ответ сохраняются как raw-история в `superseded/`,
  новая несёт поле `supersedes`. Без флага повторная валидация с другими входами по-прежнему
  отклоняется («Квитанция ревью уже существует с другими входами»).

Проверки: JSON-блок разбирается; `claims` — ровно id, назначенные текущему chunk в архивированном плане (для legacy — все id задачи); статус из словаря; у
passed/failed — хотя бы одна ссылка evidence (path + anchor); у каждой находки во всех четырёх
массивах — kind своего массива и evidence с path из патча попытки (или `intent.md`/`plan.md`/
`gates.md` для находок про артефакты); хотя бы одна ссылка ответа называет путь из патча;
`retry_instruction` — строка. Любой мусор в структуре — ошибка в списке, не traceback.
Полнота анализа отделена от серьёзности находок: необязательное поле `completeness` несёт `coverage`
из словаря `full|partial|empty|crashed`; `partial` требует `skipped` с `area` и `reason`, `empty` и
`crashed` — объяснение через `error` или пропуски; находка с `confirmation` `suspected|unconfirmed`
требует причину в `missing_evidence`; `severity` — из словаря `critical|high|medium|low`.
Покрытие не `full` блокирует чистый вердикт (см. `blocking_errors`).
Итог — JSON последней строкой: {"valid", "errors", "claims", "review"}.
Код возврата 0 — валиден, 1 — нет, 2 — неверный вызов.
"""

import importlib.util
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sdlc_common import ARTIFACTS_DIR, claims_in, diffstat, read  # noqa: E402
import review_evidence
import snapshot_base

SCHEMA_VERSION = "agent-sdlc/verify-review/v1"
SUPERSEDED_DIR = "superseded"
STATUSES = {"passed", "failed", "uncertain", "manual"}
KINDS = {"findings": {"mismatch", "uncovered_behavior"}, "scope": {"scope"},
         "invariants": {"invariant"}, "regressions": {"regression"}}
COVERAGE = {"full", "partial", "empty", "crashed"}
CONFIRMATION = {"confirmed", "suspected", "unconfirmed"}
SEVERITY = {"critical", "high", "medium", "low"}
ARTIFACT_PATHS = {"intent.md", "plan.md", "gates.md"}
GLYPH_STATUS = {"✅": "passed", "❌": "failed", "⚠": "uncertain"}


def artifact_aliases(slug):
    return {f'{ARTIFACTS_DIR}/{slug}/intent.md', f'{ARTIFACTS_DIR}/{slug}/plan.md', f'{ARTIFACTS_DIR}/gates.md'}


def extract_json(text: str):
    m = re.search(r"```json\s*\n(.*?)\n```", text, re.S)
    raw = m.group(1) if m else text
    try:
        return json.loads(raw), None
    except json.JSONDecodeError as e:
        return None, f"JSON не разбирается: {e}"


def invariant_confirmation_errors(review):
    invariants = review.get("invariants")
    if review.get("invariants_semantics") != "confirmed-only" or not isinstance(invariants, list):
        return []
    return [f"invariants[{i}].confirmation: свойство должно быть подтверждено"
            for i, item in enumerate(invariants)
            if isinstance(item, dict) and item.get("confirmation") in ("suspected", "unconfirmed")]


def blocking_errors(review):
    """Верни блокирующие категории с учётом legacy-семантики invariants."""
    errors = []
    marker = review.get('invariants_semantics')
    if marker is not None and marker != 'confirmed-only':
        errors.append('invariants_semantics должен быть confirmed-only')
    if review.get('invariants') and marker != 'confirmed-only':
        errors.append('legacy invariants без подтверждённой семантики блокируют приёмку')
    errors.extend(invariant_confirmation_errors(review))
    if any(review.get(section) for section in ('findings', 'scope', 'regressions')):
        errors.append('ответ ревью содержит блокирующую находку')
    completeness = review.get('completeness')
    if isinstance(completeness, dict) and completeness.get('coverage') in COVERAGE - {'full'}:
        errors.append('неполное покрытие ревью исключает чистый вердикт')
    return errors


def refs_of(item, where, paths, errors):
    """Ссылки evidence элемента: список валидных (path, anchor); ошибки — в errors."""
    ok, any_patch = [], False
    ev = item.get("evidence") if isinstance(item, dict) else None
    if ev is None:
        return ok, any_patch
    if not isinstance(ev, list):
        errors.append(f"{where}: evidence не массив")
        return ok, any_patch
    for ref in ev:
        if not isinstance(ref, dict) or not isinstance(ref.get("path"), str) or not ref.get("path") \
                or not isinstance(ref.get("anchor"), str) or not ref.get("anchor"):
            errors.append(f"{where}: ссылка без path/anchor")
            continue
        ok.append((ref["path"], ref["anchor"]))
        if ref["path"] in paths:
            any_patch = True
    return ok, any_patch


def validate(review, intent_claims: set, paths: set, primary_paths=None, artifact_paths=None):
    errors, statuses = [], {}
    primary_paths = set(primary_paths or ())
    artifact_paths = ARTIFACT_PATHS | set(artifact_paths or ())
    if not isinstance(review, dict):
        return ["ответ не объект"], {}
    if review.get("schema_version") not in (None, SCHEMA_VERSION):
        errors.append(f"schema_version «{review.get('schema_version')}» ≠ {SCHEMA_VERSION}")
    review.setdefault("schema_version", SCHEMA_VERSION)
    if ('invariants_semantics' in review
            and review['invariants_semantics'] != 'confirmed-only'):
        errors.append("invariants_semantics должен быть confirmed-only")
    claims = review.get("claims")
    if not isinstance(claims, list):
        errors.append("нет массива claims")
        claims = []
    ids = []
    any_patch_ref = False
    for i, c in enumerate(claims):
        if not isinstance(c, dict):
            errors.append(f"claims[{i}]: не объект")
            continue
        cid, st = c.get("id"), c.get("status")
        if isinstance(st, str) and st in GLYPH_STATUS:
            st = c["status"] = GLYPH_STATUS[st]
        ids.append(cid if isinstance(cid, str) else None)
        if st not in STATUSES:
            errors.append(f"{cid}: статус «{st}» вне {sorted(STATUSES)}")
        statuses[cid] = st
        refs, hit = refs_of(c, f"{cid}", paths, errors)
        for p, _ in refs:
            if p not in paths | artifact_paths | primary_paths:
                errors.append(f'{cid}: незакреплённое доказательство «{p}»')
        any_patch_ref = any_patch_ref or hit
        if st in ("passed", "failed") and not refs:
            errors.append(f"{cid}: статус {st} без единой ссылки evidence")
        if "remediation" in c and not isinstance(c["remediation"], str):
            errors.append(f"{cid}: remediation не строка")
        c.setdefault("remediation", "")
    valid_ids = [i for i in ids if i]
    repeated = sorted(cid for cid in set(valid_ids) if valid_ids.count(cid) > 1)
    unknown = sorted(set(valid_ids) - intent_claims)
    missing = sorted(intent_claims - set(valid_ids))
    if repeated:
        errors.append('повторные ID: ' + ', '.join(repeated))
    if unknown:
        errors.append('неизвестные ID: ' + ', '.join(unknown))
    if missing or len(valid_ids) != len(ids):
        errors.append(f"набор id не совпадает с задачей: ответ {sorted(valid_ids)} ↔ задача {sorted(intent_claims)}; "
                      f"отсутствуют: {missing}")
    for field, kinds in KINDS.items():
        items = review.get(field)
        if items is None:
            review[field] = []
            continue
        if not isinstance(items, list):
            errors.append(f"{field}: не массив")
            continue
        for i, f in enumerate(items):
            where = f"{field}[{i}]"
            if not isinstance(f, dict):
                errors.append(f"{where}: находка не объект")
                continue
            summary = f.get("summary")
            if not isinstance(summary, str) or not summary.strip():
                errors.append(f"{where}: нет summary")
            kind = f.get("kind")
            if kind is None and len(kinds) == 1:
                f["kind"] = kind = next(iter(kinds))
            if kind not in kinds:
                errors.append(f"{where}: kind «{kind}» вне {sorted(kinds)}")
            refs, hit = refs_of(f, where, paths, errors)
            if not refs:
                errors.append(f"{where} «{(summary or '')[:40]}»: без evidence")
            for p, _ in refs:
                if p not in paths | artifact_paths | primary_paths:
                    errors.append(f"{where}: ссылается на «{p}», которого нет ни в патче, ни среди артефактов")
            if refs and not any(p in paths | artifact_paths for p, _ in refs):
                errors.append(f'{where}: нет адреса объекта проверки в патче или разрешённом артефакте')
            any_patch_ref = any_patch_ref or hit
    if not any_patch_ref and paths:
        errors.append("ни одна ссылка ответа не называет путь из патча — разбор неотличим от пересказа")
    completeness = review.get("completeness")
    if completeness is not None:
        if not isinstance(completeness, dict):
            errors.append("completeness: не объект")
        else:
            unknown = sorted(set(completeness) - {"coverage", "skipped", "error", "last_checked"})
            if unknown:
                errors.append(f"completeness: неизвестные поля {', '.join(unknown)}")
            coverage = completeness.get("coverage")
            if coverage not in COVERAGE:
                errors.append(f"completeness.coverage «{coverage}» вне словаря {sorted(COVERAGE)}")
            for key in ("error", "last_checked"):
                if key in completeness and not isinstance(completeness.get(key), str):
                    errors.append(f"completeness.{key}: не строка")
            skipped = completeness.get("skipped", [])
            if not isinstance(skipped, list):
                errors.append("completeness.skipped: не массив")
                skipped = []
            for i, item in enumerate(skipped):
                if not isinstance(item, dict):
                    errors.append(f"completeness.skipped[{i}]: не объект")
                    continue
                unknown_item = sorted(set(item) - {"area", "reason"})
                if unknown_item:
                    errors.append(f"completeness.skipped[{i}]: неизвестные поля {', '.join(unknown_item)}")
                if not str(item.get("area") or "").strip() or not str(item.get("reason") or "").strip():
                    errors.append(f"completeness.skipped[{i}]: пропуск без area и причины")
            if coverage == "partial" and not skipped:
                errors.append("completeness: частичный охват требует список пропусков с причинами")
            if coverage == "full" and (skipped or str(completeness.get("error") or "").strip()
                                       or str(completeness.get("last_checked") or "").strip()):
                errors.append("completeness: полный охват несовместим с пропусками, error или last_checked")
            if coverage in ("empty", "crashed") and not skipped and not str(completeness.get("error") or "").strip():
                errors.append(f"completeness: охват «{coverage}» без error и без пропусков с причинами")
            if coverage == "crashed" and not str(completeness.get("error") or "").strip():
                errors.append("completeness: аварийный отчёт требует error — текст сбоя и последнюю проверенную область")
    for field in KINDS:
        for i, f in enumerate(review.get(field) or []):
            if not isinstance(f, dict):
                continue
            where = f"{field}[{i}]"
            if "severity" in f and f.get("severity") not in SEVERITY:
                errors.append(f"{where}: severity «{f.get('severity')}» вне словаря {sorted(SEVERITY)}")
            if "confirmation" in f and f.get("confirmation") not in CONFIRMATION:
                errors.append(f"{where}: confirmation «{f.get('confirmation')}» вне словаря {sorted(CONFIRMATION)}")
            if f.get("confirmation") in ("suspected", "unconfirmed") and not str(f.get("missing_evidence") or "").strip():
                errors.append(f"{where}: неподтверждённый вывод без причины в missing_evidence")
    errors.extend(invariant_confirmation_errors(review))
    if not isinstance(review.get("retry_instruction", ""), str):
        errors.append("retry_instruction не строка")
    review.setdefault("retry_instruction", "")
    return errors, statuses


def confirmed_answer(d, record, n, k):
    """Разреши путь подтверждённой побайтовой копии; старые квитанции используют каноническое имя."""
    name = f'chunk-{n}-attempt-{k}-review.md'
    if record.get('version') == 1:
        if 'review_path' in record:
            raise ValueError('Историческая квитанция не должна подменять путь ответа')
    elif record.get('version') == 2:
        if record.get('review_path') != name or not isinstance(record.get('source_review_path'), str) or not record['source_review_path']:
            raise ValueError('Путь подтверждённого ответа не соответствует chunk и attempt')
    else:
        raise ValueError('Неизвестная версия квитанции ревью')
    path = snapshot_base.safe_path(d, name)
    if path.is_symlink():
        raise ValueError('Подтверждённый ответ не должен быть ссылкой')
    return path


def retain_rejected(d, n, k, raw):
    """Сохрани непринятый ответ до ремонта адресов, не меняя его статусы и находки."""
    name = f'chunk-{n}-attempt-{k}-rejected-review-{snapshot_base.digest(raw)}.md'
    target = snapshot_base.safe_path(d, name)
    if target.is_symlink():
        raise ValueError('Архив непринятого ответа не должен быть ссылкой')
    if target.exists():
        if target.read_bytes() != raw:
            raise ValueError('Исторический непринятый ответ изменён')
    else:
        with target.open('xb') as output:
            output.write(raw)
    return name


def supersede_review(d, n, k, receipt, previous, reason):
    """Санкционированный пересмотр ответа ревью: прежняя квитанция и её подтверждённый ответ
    сохраняются как raw-история в `superseded/`, новая привязывается через `supersedes` с причиной.
    Сохранение истории — не удаление: порядок доказывает цепочка архивов, а не исчезнувший файл."""
    if not (reason or '').strip():
        raise ValueError('Укажи причину пересмотра ответа ревью (--reason)')
    raw_receipt = receipt.read_bytes()
    sha = snapshot_base.digest(raw_receipt)
    rel = f'{SUPERSEDED_DIR}/review-{n}-attempt-{k}-{sha}'
    archive_dir = snapshot_base.safe_path(d, rel)
    if archive_dir.exists() or archive_dir.is_symlink():
        raise ValueError('Замещённая квитанция ревью с этим хэшем уже архивирована')
    archive_dir.mkdir(parents=True)
    (archive_dir / receipt.name).write_bytes(raw_receipt)
    prior_name = previous.get('review_path', f'chunk-{n}-attempt-{k}-review.md')
    prior_review = snapshot_base.safe_path(d, prior_name, follow=False)
    archived_review = None
    if prior_review.is_file() and not prior_review.is_symlink():
        (archive_dir / prior_review.name).write_bytes(prior_review.read_bytes())
        archived_review = f'{rel}/{prior_review.name}'
    return {'path': f'{rel}/{receipt.name}', 'sha256': sha,
            'review_path': archived_review, 'reason': reason.strip()}


def assigned_claims(d, n):
    spec = importlib.util.spec_from_file_location('flow_verdict', Path(__file__).with_name('flow-verdict.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    plan, intent = module.chunk_context(d, n)
    expected, errors = module.claims_for_chunk(plan, n, claims_in(intent))
    if errors:
        raise ValueError('; '.join(errors))
    return expected


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(prog='review-validate.py', add_help=True)
    ap.add_argument('root'); ap.add_argument('slug'); ap.add_argument('n'); ap.add_argument('k'); ap.add_argument('answer')
    ap.add_argument('--supersede', action='store_true',
                    help='Санкционированный пересмотр ответа ревью той же попытки: прежняя квитанция '
                         'и ответ сохраняются как raw-история, новая привязывается через supersedes')
    ap.add_argument('--reason', help='Причина пересмотра (требуется с --supersede)')
    try:
        ns = ap.parse_args()
    except SystemExit:
        print(__doc__)
        return 2
    root, slug, n, k = Path(ns.root).resolve(), ns.slug, ns.n, ns.k
    supersede, reason = ns.supersede, ns.reason
    answer = Path(ns.answer)
    if not answer.is_absolute() and not answer.exists() and (root / answer).exists():
        answer = root / answer
    d = root / ARTIFACTS_DIR / slug
    if not answer.exists():
        print(json.dumps({"valid": False, "errors": [f"файл ответа не найден: {answer}"], "claims": {}}, ensure_ascii=False))
        return 1
    patch = d / f"chunk-{n}-attempt-{k}-diff.patch"
    paths = set(diffstat(patch.read_bytes().decode("utf-8", errors="surrogateescape"))["paths"]) if patch.exists() else set()
    try:
        raw_answer = answer.read_bytes()
    except OSError as error:
        print(json.dumps({'valid': False, 'errors': [f'Ответ недоступен для чтения: {error}'], 'claims': {}}, ensure_ascii=False))
        return 1
    review, err = extract_json(raw_answer.decode('utf-8', errors='replace'))
    if err:
        rejected = None
        try:
            rejected = retain_rejected(d, n, k, raw_answer)
        except (OSError, ValueError) as error:
            err += f'; непринятый ответ не сохранён: {error}'
        print(json.dumps({"valid": False, "errors": [err], "claims": {}, 'rejected_review_path': rejected}, ensure_ascii=False))
        return 1
    try:
        expected_claims = assigned_claims(d, n)
        primary_paths = review_evidence.verify(root, d, n, k)
        artifacts = artifact_aliases(slug)
        errors, statuses = validate(review, expected_claims, paths, primary_paths, artifacts)
        if not errors:
            record = {'version': 2, 'tool': 'review-validate.py', 'slug': slug,
                      'chunk': int(n), 'attempt': int(k), 'claim_ids': sorted(expected_claims),
                      'review_sha256': snapshot_base.digest(raw_answer),
                      'patch_sha256': snapshot_base.digest(patch.read_bytes()),
                      'primary_paths': sorted(primary_paths),
                      'review_path': f'chunk-{n}-attempt-{k}-review.md',
                      'source_review_path': str(answer.resolve())}
            receipt = d / f'.review-validation-{n}-attempt-{k}.json'
            rewrite = False
            if receipt.exists():
                previous = json.loads(receipt.read_bytes())
                expected = dict(record)
                if previous.get('version') == 1:
                    expected['version'] = 1
                    expected.pop('review_path')
                    expected.pop('source_review_path')
                previous_core = {key: value for key, value in previous.items() if key != 'supersedes'}
                if previous_core == expected:
                    record = previous          # та же привязка — идемпотентный повтор
                elif supersede:
                    record['supersedes'] = supersede_review(d, n, k, receipt, previous, reason)
                    rewrite = True
                else:
                    raise ValueError('Квитанция ревью уже существует с другими входами; '
                                     'для санкционированного пересмотра используй --supersede')
            canonical = confirmed_answer(d, record, n, k)
            if rewrite:
                canonical.write_bytes(raw_answer)
                receipt.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
            else:
                if canonical.exists():
                    if canonical.read_bytes() != raw_answer:
                        raise ValueError('Подтверждённый ответ уже существует с другими байтами')
                else:
                    with canonical.open('xb') as output:
                        output.write(raw_answer)
                if not receipt.exists():
                    with receipt.open('x', encoding='utf-8') as output:
                        json.dump(record, output, ensure_ascii=False, indent=2)
    except Exception as e:  # структура вне ожиданий — ошибка в списке, не traceback
        errors, statuses = [f"структура ответа не разбирается: {type(e).__name__}: {e}"], {}
    rejected = None
    if errors:
        try:
            rejected = retain_rejected(d, n, k, raw_answer)
        except (OSError, ValueError) as error:
            errors.append(f'Непринятый ответ не сохранён: {error}')
    print(json.dumps({"valid": not errors, "errors": errors, "claims": statuses, 'rejected_review_path': rejected,
                      "review": review if not errors else None}, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
