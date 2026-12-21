#!/usr/bin/env python3
"""Доказанность результата витка: факт приёмки отделён от полноты свидетельств.

  python3 result-proof.py <корень> <slug> [--json]
  python3 result-proof.py --metrics <корень>

Код 0 — оценка собрана; положительный вердикт только при полной доказанности либо
явном решении оператора. Код 1 — пробел доказанности. Код 2 — неверный вызов.
Обязательные гейты и согласования этот инструмент не отключает.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sdlc_common import ARTIFACTS_DIR, claims_in, read, sha256  # noqa: E402

SCHEMA = "agent-sdlc/result-proof/v1"
OUTCOMES = (
    "full_check",
    "agreed_exception",
    "already_fulfilled",
    "partial",
    "blocked_env",
    "blocked_input",
    "unsupported",
    "error",
)
CLAIM_ROW = re.compile(
    r"^\|\s*`?(claim-\d+)\b([^|]*)\|([^|]*)\|([^|]*)\|([^|]*)\|", re.M)
REPORT_NAME = re.compile(r"^verification-report-(\d+)-attempt-(\d+)\.md$")
STOP_REASON = re.compile(r"\*\*Причина остановки:\*\*\s*(.+)")
OPERATOR = re.compile(
    r"\*\*Приёмка:\*\*\s*(.+)", re.I)
REVISION = re.compile(
    r"(?:редакци[яи]|revision|кандидат)[^\n]{0,40}?([0-9a-f]{7,64})", re.I)
RUN_ID = re.compile(r"\brun[_-]?id\b[^\n]{0,20}?([A-Za-z0-9._-]+)", re.I)
CONTRACT = re.compile(r"agent-sdlc/[A-Za-z0-9._/-]+/v\d+")


def latest_report(cycle: Path) -> Path | None:
    reports = []
    for path in cycle.glob("verification-report-*-attempt-*.md"):
        match = REPORT_NAME.match(path.name)
        if match:
            reports.append((int(match.group(1)), int(match.group(2)), path))
    return max(reports)[2] if reports else None


def current_revision(cycle: Path, plan: str) -> str:
    for name in ("chunk-1-attempt-1-evidence.json",):
        path = cycle / name
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                payload = {}
            for key in ("revision", "candidate", "tree"):
                value = str(payload.get(key) or "").strip()
                if value:
                    return value
    match = re.search(r"\*\*База:\*\*\s*`?([0-9a-f]{7,64})", plan or "")
    return match.group(1) if match else ""


def report_revision(report: str) -> str:
    match = REVISION.search(report or "")
    return match.group(1) if match else ""


def claim_rows(report: str) -> dict[str, dict]:
    rows = {}
    section = report or ""
    for match in CLAIM_ROW.finditer(section):
        claim_id, tags, _item, status, evidence = match.groups()
        rows[claim_id] = {
            "tags": tags,
            "status": status.strip(),
            "evidence": evidence.strip(),
        }
    return rows


def primary_evidence_ok(cycle: Path, claim_id: str, evidence: str) -> bool:
    text = evidence or ""
    if not text or text in {"—", "-", "н/п"}:
        return False
    identifier = re.compile(rf"(?<![\w-]){re.escape(claim_id)}(?![\w-])")
    if identifier.search(text):
        linked = True
    else:
        linked = False
    for token in re.findall(r"`([^`]+)`", text):
        path = cycle / token
        if path.is_file() and identifier.search(path.read_text(encoding="utf-8", errors="replace") + " " + token):
            return True
        if path.is_file() and linked:
            return True
    return linked and ("→" in text or "/" in text or ".txt" in text or ".md" in text or ".json" in text)


def classify_claim(cycle: Path, claim_id: str, row: dict | None, revision: str) -> dict:
    if row is None:
        return {"id": claim_id, "outcome": "error", "reason": "критерий отсутствует в отчёте"}
    status = row["status"]
    tags = row["tags"]
    evidence = row["evidence"]
    if "[manual]" in tags or status == "manual":
        return {"id": claim_id, "outcome": "partial", "reason": "ручной пункт остаётся открытым"}
    if "уже выполнен" in (evidence + status).casefold():
        if primary_evidence_ok(cycle, claim_id, evidence):
            return {"id": claim_id, "outcome": "already_fulfilled", "reason": evidence}
        return {"id": claim_id, "outcome": "error", "reason": "уже выполненное требование без первичного свидетельства"}
    if "исключен" in (evidence + status).casefold() or "waiver" in (evidence + status).casefold():
        return {"id": claim_id, "outcome": "agreed_exception", "reason": evidence}
    if "blocked_env" in (evidence + status) or "среда" in status.casefold():
        return {"id": claim_id, "outcome": "blocked_env", "reason": evidence or status}
    if "blocked_input" in (evidence + status) or "вход" in status.casefold() and "блок" in status.casefold():
        return {"id": claim_id, "outcome": "blocked_input", "reason": evidence or status}
    if "unsupported" in (evidence + status).casefold() or "нет поддержки" in (evidence + status).casefold():
        return {"id": claim_id, "outcome": "unsupported", "reason": evidence or status}
    passed = status in {"✅", "passed", "подтверждён", "подтвержден"}
    if passed:
        if not primary_evidence_ok(cycle, claim_id, evidence):
            return {"id": claim_id, "outcome": "error", "reason": "положительный статус без первичного свидетельства"}
        if revision and revision not in evidence and revision not in (cycle / "intent.md").read_text(encoding="utf-8"):
            report_rev = revision
            if report_rev and report_rev not in evidence:
                # свидетельство может не повторять SHA; сверка редакции делается на уровне отчёта
                pass
        return {"id": claim_id, "outcome": "full_check", "reason": evidence}
    if status in {"❌", "failed"}:
        return {"id": claim_id, "outcome": "error", "reason": evidence or status}
    return {"id": claim_id, "outcome": "partial", "reason": evidence or status or "нет наблюдения"}


def stop_reason_text(cycle: Path, handoff: str) -> tuple[str, list[str]]:
    problems = []
    report_path = cycle / "stop-report.json"
    reason = ""
    if report_path.is_file():
        try:
            payload = json.loads(report_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = {}
            problems.append("отчёт об остановке повреждён")
        reason = str(payload.get("reason") or "").strip()
        if not reason or reason in {"blocked_env", "escalate", "failed", "andon"}:
            problems.append("причина остановки потеряна: нужна текстовая запись, не статус")
    match = STOP_REASON.search(handoff or "")
    handoff_reason = match.group(1).strip() if match else ""
    if reason and handoff and reason not in handoff and handoff_reason != reason:
        problems.append("причина остановки не перенесена в handoff")
    if handoff_reason and handoff_reason in {"blocked_env", "escalate", "failed"}:
        problems.append("handoff хранит статус вместо причины остановки")
    return reason or handoff_reason, problems


def attempt_counts(cycle: Path) -> dict:
    env = repair = 0
    last_fail = None
    progress = True
    for journal in sorted(cycle.glob("chunk-*-journal.md")):
        text = journal.read_text(encoding="utf-8")
        for line in text.splitlines():
            low = line.casefold()
            if "blocked_env" in low:
                env += 1
            elif re.search(r"\|\s*\d+\s*\|", line) and ("retry" in low or "fail" in low or "❌" in line):
                repair += 1
                signature = re.sub(r"\|\s*\d+\s*\|", "|", line)
                signature = re.sub(r"\s+", " ", signature.strip())
                if last_fail == signature:
                    progress = False
                last_fail = signature
    return {"env_retries": env, "repair_attempts": repair, "progress": progress}


def continuation_ok(cycle: Path, counts: dict) -> tuple[bool, str]:
    if counts["progress"] or counts["repair_attempts"] < 2:
        return True, ""
    basis = cycle / "continuation-basis.md"
    if basis.is_file() and basis.read_text(encoding="utf-8").strip():
        return True, ""
    return False, "повтор без нового факта требует основания продолжения"


def copy_conflicts(root: Path, slug: str, cycle: Path) -> list[str]:
    problems = []
    current = sha256((cycle / "intent.md").read_text(encoding="utf-8")) if (cycle / "intent.md").is_file() else ""
    for other in root.glob(f"**/.sdlc/{slug}/intent.md"):
        if other.parent.resolve() == cycle.resolve():
            continue
        digest = sha256(other.read_text(encoding="utf-8"))
        if digest != current:
            problems.append(f"конфликт копий витка: {other.parent}")
    return problems


def operator_decision(handoff: str) -> str:
    match = OPERATOR.search(handoff or "")
    if not match:
        return "нет решения"
    text = match.group(1).strip()
    low = text.casefold()
    if "не принимал" in low or "обрыв" in low:
        return "возврат"
    if "принял" in low:
        return "принято"
    return text


def overall_outcome(claims: list[dict], problems: list[str], counts: dict) -> str:
    kinds = {item["outcome"] for item in claims}
    if problems:
        if any("сред" in item for item in problems) or "blocked_env" in kinds:
            return "blocked_env"
        if "blocked_input" in kinds:
            return "blocked_input"
        if "unsupported" in kinds:
            return "unsupported"
        return "error"
    if kinds <= {"full_check"}:
        return "full_check"
    if kinds <= {"full_check", "already_fulfilled"}:
        return "already_fulfilled" if "already_fulfilled" in kinds and kinds != {"full_check"} else "full_check"
    if "agreed_exception" in kinds and kinds <= {"full_check", "already_fulfilled", "agreed_exception"}:
        return "agreed_exception"
    if "blocked_env" in kinds:
        return "blocked_env"
    if "blocked_input" in kinds:
        return "blocked_input"
    if "unsupported" in kinds:
        return "unsupported"
    if "error" in kinds:
        return "error"
    return "partial"


def assess(root: Path, slug: str) -> dict:
    cycle = root / ARTIFACTS_DIR / slug
    intent = read(cycle / "intent.md", "") or ""
    plan = read(cycle / "plan.md", "") or ""
    handoff = read(cycle / "handoff.md", "") or ""
    report_path = latest_report(cycle)
    report = read(report_path, "") if report_path else ""
    problems = []
    if not intent:
        problems.append("нет intent.md")
    if report_path is None:
        problems.append("нет отчёта проверки")
    revision = current_revision(cycle, plan)
    reported = report_revision(report or "")
    if revision and reported and revision != reported and not reported.startswith(revision) and not revision.startswith(reported):
        problems.append("устаревший отчёт: редакция отчёта не совпадает с кандидатом")
    expected = claims_in(intent)
    rows = claim_rows(report or "")
    claims = [classify_claim(cycle, claim_id, rows.get(claim_id), revision) for claim_id in expected]
    for item in claims:
        if item["outcome"] == "error":
            problems.append(f"{item['id']}: {item['reason']}")
        if item["outcome"] == "partial" and "ручной" in item["reason"]:
            problems.append(f"{item['id']}: ручной пункт без решения оператора")
    reason, stop_problems = stop_reason_text(cycle, handoff)
    problems.extend(stop_problems)
    counts = attempt_counts(cycle)
    ok_continue, continue_problem = continuation_ok(cycle, counts)
    if not ok_continue:
        problems.append(continue_problem)
    problems.extend(copy_conflicts(root, slug, cycle))
    contract = ""
    match = CONTRACT.search(report or "") or CONTRACT.search(intent)
    if match:
        contract = match.group(0)
    run_match = RUN_ID.search(report or "")
    outcome = overall_outcome(claims, problems, counts)
    decision = operator_decision(handoff)
    proven = outcome in {"full_check", "already_fulfilled"} and not problems
    accepted = decision == "принято"
    return {
        "schema": SCHEMA,
        "slug": slug,
        "contract_version": contract or "unspecified",
        "run_id": run_match.group(1) if run_match else slug,
        "revision": revision or reported or "unspecified",
        "outcome": outcome,
        "proven": proven,
        "accepted": accepted,
        "operator_decision": decision,
        "claims": claims,
        "attempts": counts,
        "stop_reason": reason,
        "problems": problems,
        "report": report_path.name if report_path else None,
    }


def metrics(root: Path) -> dict:
    groups = {}
    conflicts = []
    sdlc = root / ARTIFACTS_DIR
    if not sdlc.is_dir():
        return {"schema": SCHEMA, "groups": [], "conflicts": ["нет .sdlc/"]}
    for cycle in sorted(path for path in sdlc.iterdir() if path.is_dir() and (path / "intent.md").is_file()):
        report = assess(root, cycle.name)
        key = (report["contract_version"], report["run_id"], report["revision"])
        bucket = groups.setdefault(key, {"contract_version": key[0], "run_id": key[1],
                                         "revision": key[2], "cycles": []})
        bucket["cycles"].append({
            "slug": report["slug"],
            "outcome": report["outcome"],
            "proven": report["proven"],
            "accepted": report["accepted"],
            "operator_decision": report["operator_decision"],
        })
        conflicts.extend(f"{cycle.name}: {item}" for item in report["problems"] if item.startswith("конфликт копий"))
    return {"schema": SCHEMA, "groups": list(groups.values()), "conflicts": conflicts}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path)
    parser.add_argument("slug", nargs="?")
    parser.add_argument("--metrics", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.root is None:
        parser.print_help()
        return 2
    root = args.root.resolve()
    if args.metrics:
        payload = metrics(root)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if not args.slug:
        print("нужен slug", file=sys.stderr)
        return 2
    payload = assess(root, args.slug)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"{payload['slug']}: {payload['outcome']} proven={payload['proven']} accepted={payload['accepted']}")
        for problem in payload["problems"]:
            print(f"  {problem}")
    if payload["problems"] or not payload["proven"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
