"""``diy`` / ``diy chat``: interaktywny czat z agentem (F-01) i ``diy threads`` (F-21)."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from diy_agent_toolkit import COMMAND_NAME
from diy_agent_toolkit.cli._common import (
    AddDirOpt,
    AddDirWriteOpt,
    ShellOpt,
    apply_security,
    eprint,
    guarded,
    load_cli_registry,
    registry_notes,
)
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.config import Profile, Settings
    from diy_agent_toolkit.core.session import ChatSession
    from diy_agent_toolkit.core.threads import ThreadStore

HISTORY_FILE = "history.jsonl"


def _workspace(path: Path | None) -> Path:
    workspace = (path or Path.cwd()).resolve()
    if not workspace.is_dir():
        raise ConfigError(
            tr("Katalog roboczy {workspace} nie istnieje.").format(workspace=workspace)
        )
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
                tr("W tym katalogu nie ma jeszcze zapisanych rozmów."),
                hint=tr("Zacznij nową: {COMMAND_NAME}").format(COMMAND_NAME=COMMAND_NAME),
            )
        return latest.id
    return None


@guarded
def chat(
    profile_name: Annotated[
        str | None,
        typer.Option(
            "--profile", "-p", help=tr("Profil z konfiguracji (domyślnie default_profile).")
        ),
    ] = None,
    model_name: Annotated[
        str | None, typer.Option("--model", "-m", help=tr("Nadpisz model z profilu."))
    ] = None,
    workspace_opt: Annotated[
        Path | None,
        typer.Option("--workspace", "-C", help=tr("Katalog roboczy agenta (domyślnie bieżący).")),
    ] = None,
    resume: Annotated[
        str | None,
        typer.Option("--resume", "-r", help=tr("Wznów rozmowę o podanym id (lub jego początku).")),
    ] = None,
    cont: Annotated[
        bool,
        typer.Option("--continue", "-c", help=tr("Wznów ostatnią rozmowę w tym katalogu.")),
    ] = False,
    read_only: Annotated[
        bool,
        typer.Option("--read-only", help=tr("Agent może tylko czytać pliki, bez zapisu.")),
    ] = False,
    plain: Annotated[
        bool,
        typer.Option(
            "--plain",
            help=tr(
                "Tryb liniowy bez pełnego ekranu (stare terminale, SSH, przekierowane wejście)."
            ),
        ),
    ] = False,
    agent_name: Annotated[
        str,
        typer.Option(
            "--agent", "-a", help=tr("Agent z .diy/agents/<nazwa>.toml (domyślnie default).")
        ),
    ] = "default",
    shell: ShellOpt = None,
    add_dir: AddDirOpt = None,
    add_dir_write: AddDirWriteOpt = None,
) -> int:
    from diy_agent_toolkit.core import config, providers, usage
    from diy_agent_toolkit.core.builder import pick_profile
    from diy_agent_toolkit.core.threads import ThreadStore

    usage.set_source("chat")  # kalkulator kosztów (F-09)

    workspace = _workspace(workspace_opt)
    config.load_env_files(workspace)
    settings = apply_security(config.load_settings(workspace), shell, add_dir, add_dir_write)
    registry = load_cli_registry(workspace, settings, ask=True)
    profile: Profile = pick_profile(settings, registry.agent(agent_name), profile_name, model_name)
    providers.require_api_key(profile)
    notes = registry_notes(registry)
    security = settings.security
    if security.shell.enabled:
        allow = ", ".join(security.shell.allow) or "pusta"
        notes.append(
            tr("Powłoka włączona: komendy spoza listy pytają o zgodę (lista: {allow}).").format(
                allow=allow
            )
        )
    for extra in security.dirs:
        mode = "zapis" if extra.write else "odczyt"
        notes.append(
            tr("Dostęp poza workspace ({mode}): {path} jako {mount}").format(
                mode=mode, path=extra.path, mount=extra.mount
            )
        )

    # Profile bez weryfikacji certyfikatów (F-37): ostrzeżenie na ekranie startowym,
    # także dla profili podagentów i tych, na które przełączy /model.
    for candidate in settings.profiles.values():
        note = providers.insecure_note(candidate)
        if note is not None:
            notes.append(note)
            providers.mark_warned(candidate.name)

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
                registry=registry,
                agent_name=agent_name,
            )

        if _plain_wanted(plain):
            from diy_agent_toolkit.tui.plain import PlainChat
            from diy_agent_toolkit.tui.widgets import InputHistory

            for note in notes:
                eprint(note)
            return PlainChat(
                make_session(),
                error_formatter=format_error,
                history=InputHistory(history_path),
            ).run()

        from diy_agent_toolkit.tui.app import ChatApp

        # stderr psułby pełny ekran; ostrzeżenia są w banerze.
        providers.insecure_warning_sink = None

        lines = (
            [tr("Sieć: {describe}").format(describe=settings.network.describe())]
            if settings.network.proxy
            else []
        )
        banner = "\n".join([*lines, *notes])
        app = ChatApp(
            make_session,
            history_path=history_path,
            error_formatter=format_error,
            banner=banner,
        )
        app.run()
        if app.session is not None and app.session.info() is not None:
            resume_hint = f"{COMMAND_NAME} chat --resume {app.session.thread_id}"
            print(tr("Rozmowa zapisana. Wznowienie: {resume_hint}").format(resume_hint=resume_hint))
        return 0
    finally:
        store.close()


@guarded
def threads(
    workspace_opt: Annotated[
        Path | None,
        typer.Option("--workspace", "-C", help=tr("Katalog roboczy (domyślnie bieżący).")),
    ] = None,
    all_dirs: Annotated[
        bool, typer.Option("--all", "-a", help=tr("Rozmowy ze wszystkich katalogów."))
    ] = False,
    delete: Annotated[
        str | None, typer.Option("--delete", help=tr("Usuń rozmowę o podanym id."))
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help=tr("Ile rozmów pokazać."))] = 20,
) -> int:
    from diy_agent_toolkit.core.threads import ThreadStore

    workspace = _workspace(workspace_opt)
    with ThreadStore() as store:
        if delete:
            info = store.find(delete, None if all_dirs else workspace)
            store.delete(info.id)
            print(
                tr("Usunięto rozmowę {id} ({x}).").format(
                    id=info.id, x=info.title or tr("bez tytułu")
                )
            )
            return 0
        items = store.list(None if all_dirs else workspace, limit=limit)
        if not items:
            where = "" if all_dirs else tr(" w tym katalogu")
            print(
                tr(
                    "Brak zapisanych rozmów{where}. Nową zaczniesz poleceniem {COMMAND_NAME}."
                ).format(where=where, COMMAND_NAME=COMMAND_NAME)
            )
            return 0
        for info in items:
            line = f"{info.id}  {info.when()}  {info.model:<16}  {info.title or tr('(bez tytułu)')}"
            if all_dirs:
                line += f"  [{info.workspace}]"
            print(line)
        print(
            tr(
                "\nWznowienie: {COMMAND_NAME} chat --resume <id>  (ostatnia: "
                "{COMMAND_NAME} chat -c)"
            ).format(COMMAND_NAME=COMMAND_NAME)
        )
    return 0
