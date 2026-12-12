"""``diy cost``: kalkulator kosztów (F-09).

- ``diy cost`` pokazuje tokeny i koszt każdego profilu i modelu od ostatniego resetu,
- ``diy cost --all`` całą historię, ``--json`` wynik dla skryptów,
- ``diy cost reset [--profile P]`` zaczyna liczenie od zera (historia zostaje).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from diy_agent_toolkit.cli._common import eprint, guarded
from diy_agent_toolkit.core.errors import ConfigError

if TYPE_CHECKING:
    from diy_agent_toolkit.core.config import Settings

app = typer.Typer(
    help=(
        "Kalkulator kosztów: tokeny wejścia, wyjścia i z cache oraz koszt każdego profilu. "
        'Ceny w config.toml: \\[prices."<model>"] input/output/cache_read/cache_write '
        "(USD za 1 mln tokenów)."
    ),
    invoke_without_command=True,
    no_args_is_help=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)

ProfileOpt = Annotated[
    str | None, typer.Option("--profile", "-p", help="Tylko ten profil (domyślnie wszystkie).")
]
WorkspaceOpt = Annotated[
    Path | None,
    typer.Option(
        "--workspace",
        "-C",
        help="Katalog projektu, którego config.toml też czytać (ceny projektu).",
    ),
]


def _settings(workspace: Path | None) -> Settings:
    from diy_agent_toolkit.core import config

    root = (workspace or Path.cwd()).expanduser().resolve()
    return config.load_settings(root if root.is_dir() else None)


@app.callback()
def main(
    ctx: typer.Context,
    profile: ProfileOpt = None,
    all_time: Annotated[
        bool, typer.Option("--all", help="Cała historia, bez względu na reset.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Wynik jako JSON.")] = False,
    workspace: WorkspaceOpt = None,
) -> None:
    if ctx.invoked_subcommand is not None:
        return
    show(profile=profile, all_time=all_time, as_json=as_json, workspace=workspace)


@guarded
def show(*, profile: str | None, all_time: bool, as_json: bool, workspace: Path | None) -> int:
    from diy_agent_toolkit.core import usage

    settings = _settings(workspace)
    with usage.UsageStore() as store:
        rows = store.totals(profile=profile, all_time=all_time)
    if as_json:
        data = {
            "rows": [usage.totals_to_dict(r, settings.prices) for r in rows],
            "all_time": all_time,
        }
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    lines = usage.report_lines(rows, settings.prices)
    if not rows and not all_time:
        lines.append("Cała historia: diy cost --all.")
    print("\n".join(lines))
    return 0


@app.command("reset", help="Licz od zera (profil albo wszystkie). Historia zostaje.")
@guarded
def reset(profile: ProfileOpt = None, workspace: WorkspaceOpt = None) -> int:
    from diy_agent_toolkit.core import usage

    if profile is not None:
        settings = _settings(workspace)
        if profile not in settings.profiles:
            known = ", ".join(sorted(settings.profiles)) or "(brak)"
            raise ConfigError(f"Nie ma profilu {profile!r}. Dostępne profile: {known}.")
    with usage.UsageStore() as store:
        store.reset(profile)
    scope = f"profilu {profile}" if profile else "wszystkich profili"
    eprint(f"Liczniki {scope} wyzerowane. Historia zostaje: diy cost --all.")
    return 0
