"""Log przebiegów przepływów w ``~/.diy/runs/<data>-<przepływ>/run.json`` (F-57).

Plik ``run.json`` jest zapisywany na początku przebiegu i po każdym kroku, więc po awarii
(np. zabity proces z crona) widać, na którym kroku się zatrzymał.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from diy_agent_toolkit.core import config
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

RUNS_DIR = "runs"
RUN_FILE = "run.json"


def runs_dir() -> Path:
    return config.diy_home() / RUNS_DIR


def new_run_dir(flow_name: str, started: datetime) -> Path:
    """Nowy katalog przebiegu, np. ``20261207-104501-raport``; przy kolizji z sufiksem."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "-", flow_name) or "przeplyw"
    base = runs_dir() / f"{started:%Y%m%d-%H%M%S}-{safe}"
    candidate = base
    number = 2
    while True:
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            candidate = base.with_name(f"{base.name}-{number}")
            number += 1


def write_run(directory: Path, data: dict[str, Any]) -> None:
    """Zapis atomowy (plik tymczasowy + zamiana), żeby ``diy flow runs`` nie czytał połówki."""
    path = directory / RUN_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


@dataclass(frozen=True)
class RunInfo:
    id: str
    path: Path
    data: dict[str, Any]

    @property
    def flow(self) -> str:
        return str(self.data.get("flow", "?"))

    @property
    def status(self) -> str:
        return str(self.data.get("status", "?"))

    @property
    def started(self) -> str:
        return str(self.data.get("started", ""))

    @property
    def duration(self) -> float | None:
        value = self.data.get("duration_s")
        return float(value) if isinstance(value, (int, float)) else None


def _read(path: Path) -> RunInfo | None:
    try:
        data = json.loads((path / RUN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return RunInfo(id=path.name, path=path, data=data)


def iter_runs(flow: str | None = None) -> Iterator[RunInfo]:
    """Przebiegi od najnowszego."""
    root = runs_dir()
    if not root.is_dir():
        return
    for path in sorted((p for p in root.iterdir() if p.is_dir()), reverse=True):
        info = _read(path)
        if info is None or (flow is not None and info.flow != flow):
            continue
        yield info


def get_run(run_id: str) -> RunInfo:
    """Przebieg po id (nazwie katalogu) albo jego początku, np. ``20261207-1045``."""
    root = runs_dir()
    exact = root / run_id
    if exact.is_dir():
        info = _read(exact)
        if info is not None:
            return info
    matches = [r for r in iter_runs() if r.id.startswith(run_id)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ConfigError(
            tr("Nie ma przebiegu {run_id!r}.").format(run_id=run_id),
            hint=tr("Lista: diy flow runs."),
        )
    raise ConfigError(
        tr("Kilka przebiegów pasuje do {run_id!r}: {x}.").format(
            run_id=run_id, x=", ".join(m.id for m in matches[:5])
        ),
        hint=tr("Podaj dłuższy początek id."),
    )
