from __future__ import annotations

import csv
import json
import shutil
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


@dataclass(frozen=True)
class Report:
    outdir: Path
    completed_ns: int
    rows: int
    partial: bool


def is_week(start: date, end: date) -> bool:
    return start.weekday() == 0 and end - start == timedelta(days=6)


def record(outdir: Path, start: date, end: date, court: str | None, rows: int) -> None:
    if not is_week(start, end) or not (outdir / "report.xlsx").is_file() or not (outdir / "run_log.csv").is_file():
        return
    with (outdir / "run_log.csv").open(encoding="utf-8-sig", newline="") as file:
        partial = next(csv.DictReader(file), None) is not None
    temp = outdir / ".week-report.tmp"
    temp.write_text(json.dumps({
        "start": start.isoformat(), "end": end.isoformat(), "court": court,
        "rows": rows, "partial": partial,
    }), encoding="utf-8")
    temp.replace(outdir / "week-report.json")


def legacy_report(log: Path, start: date, court: str | None, all_courts: set[str]) -> tuple[int, bool] | None:
    outdir = log.parent
    dates = {(start + timedelta(days=offset)).isoformat() for offset in range(7)}
    hosts = {court} if court else all_courts
    expected = {(host, day) for host in hosts for day in dates}
    attempted = {(path.parent.name, path.stem) for path in outdir.glob("cache/schedules/*/*.html")}
    with log.open(encoding="utf-8-sig", newline="") as file:
        failures = list(csv.DictReader(file))
    for row in failures:
        url = urlsplit(row.get("URL") or "")
        days = parse_qs(url.query).get("H_date", [])
        if days and url.hostname:
            day, month, year = days[0].split(".")
            attempted.add((url.hostname, f"{year}-{month}-{day}"))
    if attempted != expected:
        return None
    with (outdir / "report.csv").open(encoding="utf-8-sig", newline="") as file:
        rows = sum(1 for _ in csv.DictReader(file))
    return rows, bool(failures)


def find(root: Path, start: date, end: date, court: str | None, all_courts: set[str]) -> Report | None:
    if not is_week(start, end):
        return None
    logs = list((root / "bot").glob("*/run_log.csv"))
    if court is None:
        weekly_log = root / "weekly-sgsn" / start.isoformat() / "run_log.csv"
        if weekly_log.exists():
            logs.append(weekly_log)
    candidates = []
    for log in logs:
        try:
            candidates.append((log.stat().st_mtime_ns, log))
        except OSError:
            continue
    for stamp, log in sorted(candidates, reverse=True):
        outdir = log.parent
        try:
            xlsx = outdir / "report.xlsx"
            csv_file = outdir / "report.csv"
            if any(not p.is_file() or p.stat().st_mtime_ns > stamp for p in (xlsx, csv_file)):
                continue
            manifest = outdir / "week-report.json"
            if manifest.exists():
                data = json.loads(manifest.read_text(encoding="utf-8"))
                if (data["start"], data["end"], data["court"]) != (start.isoformat(), end.isoformat(), court):
                    continue
                details = data["rows"], data["partial"]
            else:
                details = legacy_report(log, start, court, all_courts)
            if details is None:
                continue
            rows, partial = details
            if rows == 0 and partial:
                continue
            return Report(outdir, stamp, rows, partial)
        except (OSError, UnicodeError, csv.Error, ValueError, TypeError, KeyError):
            continue
    return None


def copy_files(report: Report, destination: Path, names: list[str]) -> None:
    marker = report.outdir / "run_log.csv"
    for name in names:
        source = report.outdir / name
        if not source.is_file():
            if name in {"report.xlsx", "report.csv", marker.name}:
                raise ValueError("Готовая выгрузка больше недоступна.")
            continue
        if source.stat().st_mtime_ns > report.completed_ns:
            raise ValueError("Сохранённая выгрузка обновляется. Попробуйте ещё раз.")
        shutil.copyfile(source, destination / name)
        if source.stat().st_mtime_ns > report.completed_ns:
            raise ValueError("Сохранённая выгрузка обновляется. Попробуйте ещё раз.")
    if marker.stat().st_mtime_ns != report.completed_ns:
        raise ValueError("Сохранённая выгрузка обновилась. Попробуйте ещё раз.")
