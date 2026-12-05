"""``diy`` / ``diy chat``: interaktywny czat z agentem (F-01) i ``diy threads`` (F-21)."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from diy_agent_toolkit import COMMAND_NAME
from diy_agent_toolkit.cli._common import guarded
from diy_agent_toolkit.core.errors import ConfigError

if TYPE_CHECKING:
    from diy_agent_toolkit.core.config import Profile, Settings
    from diy_agent_toolkit.core.session import ChatSession
    from diy_agent_toolkit.core.threads import ThreadStore

HISTORY_FILE = "history.jsonl"


def _workspace(path: Path | None) -> Path:
    workspace = (path or Path.cwd()).resolve()
    if not workspace.is_dir():
        raise ConfigError(f"Katalog roboczy {workspace} nie istnieje.")
    return workspace


def _error_formatter(
    settings: Settings,
) -> Callable[[BaseException, ChatSession | None], str]:
    from diy_agent_toolkit.core import providers
    from diy_agent_toolkit.tui.app import default_error

    def format_error(exc: BaseException, session: ChatSession | None) -> str:
        if session is not None:
            friendly = providers.describe_provider_error(exc, session.profile, settings.network)
            if friendly is not None:
                exc = friendly
        return default_error(exc, session)

    return format_error


def _plain_wanted(plain: bool) -> bool:
    if plain or os.environ.get("DIY_PLAIN"):
        return True
    # Bez terminala (przekierowane wejście/wyjście) pełny ekran nie ma sensu.
    return not (sys.stdin.isatty() and sys.stdout.isatty())


def _resolve_thread(
    store: ThreadStore, workspace: Path, resume: str | None, cont: bool
) -> str | None:
    if resume:
        return store.find(resume, workspace).id
    if cont:
        latest = store.latest(workspace)
        if latest is None:
            raise ConfigError(
                "W tym katalogu nie ma jeszcze zapisanych rozmów.",
                hint=f"Zacznij nową: {COMMAND_NAME}",
            )
        return latest.id
    return None


@guarded
def chat(
    profile_name: Annotated[
        str | None,
        typer.Option("--profile", "-p", help="Profil z konfiguracji (domyślnie default_profile)."),
    ] = None,
    model_name: Annotated[
        str | None, typer.Option("--model", "-m", help="Nadpisz model z profilu.")
    ] = None,
    workspace_opt: Annotated[
        Path | None,
        typer.Option("--workspace", "-C", help="Katalog roboczy agenta (domyślnie bieżący)."),
    ] = None,
    resume: Annotated[
        str | None,
        typer.Option("--resume", "-r", help="Wznów rozmowę o podanym id (lub jego początku)."),
    ] = None,
    cont: Annotated[
        bool,
        typer.Option("--continue", "-c", help="Wznów ostatnią rozmowę w tym katalogu."),
    ] = False,
    read_only: Annotated[
        bool,
        typer.Option("--read-only", help="Agent może tylko czytać pliki, bez zapisu."),
    ] = False,
    plain: Annotated[
        bool,
        typer.Option(
            "--plain",
            help="Tryb liniowy bez pełnego ekranu (stare terminale, SSH, przekierowane wejście).",
        ),
    ] = False,
) -> int:
    from diy_agent_toolkit.core import config, providers
    from diy_agent_toolkit.core.threads import ThreadStore

    workspace = _workspace(workspace_opt)
    config.load_env_files(workspace)
    settings = config.load_settings(workspace)
    profile: Profile = settings.profile(profile_name)
    if model_name:
        profile = replace(profile, model=model_name)
    providers.require_api_key(profile)

    store = ThreadStore()
    try:
        thread_id = _resolve_thread(store, workspace, resume, cont)
        format_error = _error_formatter(settings)
        history_path = config.diy_home() / HISTORY_FILE

        def make_session() -> ChatSession:
            from diy_agent_toolkit.core.session import ChatSession

            return ChatSession(
                settings=settings,
                profile=profile,
                workspace=workspace,
                store=store,
                model_factory=lambda p: providers.build_chat_model(p, settings.network),
                read_only=read_only,
                thread_id=thread_id,
            )

        if _plain_wanted(plain):
            from diy_agent_toolkit.tui.plain import PlainChat
            from diy_agent_toolkit.tui.widgets import InputHistory

            return PlainChat(
                make_session(),
                error_formatter=format_error,
                history=InputHistory(history_path),
            ).run()

        from diy_agent_toolkit.tui.app import ChatApp

        banner = f"Sieć: {settings.network.describe()}" if settings.network.proxy else ""
        app = ChatApp(
            make_session,
            history_path=history_path,
            error_formatter=format_error,
            banner=banner,
        )
        app.run()
        if app.session is not None and app.session.info() is not None:
            resume_hint = f"{COMMAND_NAME} chat --resume {app.session.thread_id}"
            print(f"Rozmowa zapisana. Wznowienie: {resume_hint}")
        return 0
    finally:
        store.close()


@guarded
def threads(
    workspace_opt: Annotated[
        Path | None,
        typer.Option("--workspace", "-C", help="Katalog roboczy (domyślnie bieżący)."),
    ] = None,
    all_dirs: Annotated[
        bool, typer.Option("--all", "-a", help="Rozmowy ze wszystkich katalogów.")
    ] = False,
    delete: Annotated[
        str | None, typer.Option("--delete", help="Usuń rozmowę o podanym id.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Ile rozmów pokazać.")] = 20,
) -> int:
    from diy_agent_toolkit.core.threads import ThreadStore

    workspace = _workspace(workspace_opt)
    with ThreadStore() as store:
        if delete:
            info = store.find(delete, None if all_dirs else workspace)
            store.delete(info.id)
            print(f"Usunięto rozmowę {info.id} ({info.title or 'bez tytułu'}).")
            return 0
        items = store.list(None if all_dirs else workspace, limit=limit)
        if not items:
            where = "" if all_dirs else " w tym katalogu"
            print(f"Brak zapisanych rozmów{where}. Nową zaczniesz poleceniem {COMMAND_NAME}.")
            return 0
        for info in items:
            line = f"{info.id}  {info.when()}  {info.model:<16}  {info.title or '(bez tytułu)'}"
            if all_dirs:
                line += f"  [{info.workspace}]"
            print(line)
        print(
            f"\nWznowienie: {COMMAND_NAME} chat --resume <id>  (ostatnia: {COMMAND_NAME} chat -c)"
        )
    return 0
