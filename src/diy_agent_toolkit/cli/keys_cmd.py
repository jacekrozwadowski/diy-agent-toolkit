"""``diy keys``: klucze API i hasła, w ``.env`` albo w systemowym magazynie haseł (F-35).

- ``diy keys`` (``list``) pokazuje znane klucze, skąd pochodzą i kto ich używa, bez wartości,
- ``diy keys set NAZWA`` zapisuje wartość (pyta o nią bez echa),
- ``diy keys move NAZWA --to keyring|env`` przenosi klucz między plikiem a magazynem,
- ``diy keys delete NAZWA`` usuwa klucz z magazynu i z ``~/.diy/.env``.
"""

from __future__ import annotations

import getpass
import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated

import typer

from diy_agent_toolkit.cli._common import eprint, guarded
from diy_agent_toolkit.cli.init_cmd import Store
from diy_agent_toolkit.core import config, keystore
from diy_agent_toolkit.core.errors import ConfigError

app = typer.Typer(
    help=(
        "Klucze API i hasło do proxy: lista ze źródłem, zapis i przenoszenie między "
        "~/.diy/.env a systemowym magazynem haseł (dodatek \\[keyring])."
    ),
    invoke_without_command=True,
    no_args_is_help=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)

WorkspaceOpt = Annotated[
    Path | None,
    typer.Option("--workspace", "-C", help="Katalog projektu (jego .env i config.toml)."),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Wynik jako JSON.")]


@dataclass
class KeyRow:
    name: str
    source: str
    used_by: str
    value: str


def _workspace(opt: Path | None) -> Path | None:
    root = (opt or Path.cwd()).expanduser().resolve()
    return root if root.is_dir() else None


def _mask(value: str | None) -> str:
    if not value:
        return ""
    from diy_agent_toolkit.core.doctor import mask_secret

    return mask_secret(value)


def _rows(workspace: Path | None) -> list[KeyRow]:
    from dotenv import dotenv_values

    from diy_agent_toolkit.core import tls

    before = set(os.environ)
    files = config.load_env_files(workspace)
    users: dict[str, list[str]] = {}
    try:
        settings = config.load_settings(workspace)
    except ConfigError:
        settings = None
    if settings is not None:
        builtin = config.builtin_profiles()
        for name, profile in sorted(settings.profiles.items()):
            env = profile.key_env()
            custom = builtin.get(name) != profile or name == settings.default_profile
            if env and (custom or os.environ.get(env)):
                users.setdefault(env, []).append(f"profil {name}")
        net = settings.network
        if net.proxy:
            users.setdefault(net.proxy_user_env, []).append("proxy (login)")
            users.setdefault(net.proxy_password_env, []).append("proxy (hasło)")
    if os.environ.get(tls.TOKEN_ENV):
        users.setdefault(tls.TOKEN_ENV, []).append("serwer diy mcp")
    in_files: dict[str, Path] = {}
    for path in files:
        for name in dotenv_values(path):
            in_files.setdefault(name, path)
    stored = keystore.names()
    names = sorted({*users, *in_files, *stored})
    rows = []
    for name in names:
        if name in before and os.environ.get(name):
            source = "zmienna środowiskowa"
        elif name in in_files:
            source = str(in_files[name])
        elif keystore.was_loaded(name):
            source = "magazyn haseł"
        elif name in stored:
            source = "magazyn haseł (nie odczytano)"
        else:
            source = "brak"
        if name in stored and not source.startswith("magazyn"):
            source += " · też w magazynie (niżej w kolejności)"
        rows.append(
            KeyRow(name, source, ", ".join(users.get(name, [])), _mask(os.environ.get(name)))
        )
    return rows


@app.callback()
def main(ctx: typer.Context, workspace: WorkspaceOpt = None, as_json: JsonOpt = False) -> None:
    if ctx.invoked_subcommand is None:
        list_keys(workspace=workspace, as_json=as_json)


@app.command("list")
@guarded
def list_keys(workspace: WorkspaceOpt = None, as_json: JsonOpt = False) -> int:
    """Znane klucze: źródło (kolejność: środowisko, .env, magazyn haseł) i kto ich używa."""
    rows = _rows(_workspace(workspace))
    state = keystore.status()
    problem = keystore.problem()
    if as_json:
        out = {
            "keyring": {
                "installed": state.installed,
                "available": state.available,
                "detail": state.detail,
                "disabled": keystore.disabled(),
                "problem": problem,
            },
            "keys": [asdict(r) for r in rows],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    print(f"Magazyn haseł: {state.detail}" + (" (odczyt wyłączony)" if keystore.disabled() else ""))
    if problem:
        print(f"Uwaga: {problem}")
    if not rows:
        print("Brak kluczy. Dodaj: diy init albo diy keys set NAZWA.")
        return 0
    width = max(len(r.name) for r in rows)
    for r in rows:
        extra = f" · {r.used_by}" if r.used_by else ""
        value = f" = {r.value}" if r.value else ""
        print(f"  {r.name:<{width}}{value}  ({r.source}){extra}")
    if not state.installed:
        print(f"Klucze w magazynie haseł systemu: {keystore.INSTALL_HINT}")
    return 0


def _store(opt: Store | None) -> str:
    if opt is None:
        return keystore.default_store()
    if opt == Store.keyring:
        state = keystore.status()
        if not state.available:
            raise ConfigError(
                f"Magazyn haseł niedostępny: {state.detail}.",
                hint=keystore.INSTALL_HINT if not state.installed else "Użyj --store env.",
            )
    return opt.value


def _check_name(name: str) -> str:
    clean = name.strip()
    if not clean or not all(c.isalnum() or c == "_" for c in clean) or clean[0].isdigit():
        raise ConfigError(
            f"Zła nazwa klucza {name!r}.",
            hint="Nazwa zmiennej: litery, cyfry i _, np. OPENAI_API_KEY.",
        )
    return clean


@app.command("set")
@guarded
def set_key(
    name: Annotated[str, typer.Argument(help="Nazwa zmiennej, np. OPENAI_API_KEY.")],
    store: Annotated[
        Store | None,
        typer.Option(
            "--store",
            help="keyring (magazyn haseł) albo env (~/.diy/.env). Domyślnie magazyn, gdy działa.",
            show_default=False,
        ),
    ] = None,
    stdin: Annotated[
        bool, typer.Option("--stdin", help="Wczytaj wartość ze standardowego wejścia.")
    ] = False,
) -> int:
    """Zapisz klucz (wartość wpisujesz bez echa, więc nie trafia do historii powłoki)."""
    key = _check_name(name)
    where_to = _store(store)
    if stdin or not sys.stdin.isatty():
        value = sys.stdin.readline().strip()
    else:
        value = getpass.getpass(f"Wartość {key}: ").strip()
    if not value:
        raise ConfigError("Pusta wartość, nic nie zapisano.")
    where = keystore.store_secret(key, value, where_to)
    print(f"{key} zapisany w {where}")
    return 0


@app.command("move")
@guarded
def move_key(
    name: Annotated[str, typer.Argument(help="Nazwa zmiennej, np. ANTHROPIC_API_KEY.")],
    to: Annotated[
        Store, typer.Option("--to", help="Dokąd: keyring (magazyn haseł) albo env (~/.diy/.env).")
    ],
) -> int:
    """Przenieś klucz z ~/.diy/.env do magazynu haseł albo odwrotnie."""
    from dotenv import dotenv_values

    key = _check_name(name)
    target = _store(to)
    env_path = config.diy_home() / config.ENV_FILE
    if target == keystore.KEYRING:
        value = dotenv_values(env_path).get(key) if env_path.is_file() else None
        if not value:
            if key in keystore.names():
                print(f"{key} już jest w magazynie haseł.")
                return 0
            raise ConfigError(f"Nie ma {key} w {env_path}.", hint=f"Zapisz go: diy keys set {key}")
    else:
        value = keystore.get(key) if key in keystore.names() else None
        if not value:
            raise ConfigError(
                f"Nie ma {key} w magazynie haseł.",
                hint=f"Zapisz go: diy keys set {key} --store env",
            )
    where = keystore.store_secret(key, value, target)
    print(f"{key} przeniesiony do: {where}")
    return 0


@app.command("delete")
@guarded
def delete_key(
    name: Annotated[str, typer.Argument(help="Nazwa zmiennej.")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Nie pytaj o potwierdzenie.")] = False,
) -> int:
    """Usuń klucz z magazynu haseł i z ~/.diy/.env (zmienne środowiskowe zostają)."""
    key = _check_name(name)
    if not yes and sys.stdin.isatty():
        answer = input(f"Usunąć {key} z magazynu haseł i z ~/.diy/.env? [t/N]: ").strip().lower()
        if answer not in ("t", "tak", "y", "yes"):
            print("Nic nie usunięto.")
            return 0
    removed = []
    if keystore.delete(key):
        removed.append("magazyn haseł")
    if config.remove_env_value(key):
        removed.append(str(config.diy_home() / config.ENV_FILE))
    if not removed:
        eprint(f"Nie znaleziono {key} ani w magazynie haseł, ani w ~/.diy/.env.")
        return 1
    print(f"Usunięto {key}: {', '.join(removed)}")
    return 0
