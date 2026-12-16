"""Polecenia z ukośnikiem (F-05), wspólne dla TUI i trybu liniowego."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.session import ChatSession
    from diy_agent_toolkit.core.threads import ThreadInfo

COMMANDS: dict[str, str] = {
    "/help": tr("ta pomoc"),
    tr("/model [nazwa]"): tr("pokaż model albo zmień: nazwa profilu lub modelu"),
    "/tools": tr("narzędzia agenta (* = wymaga zatwierdzenia)"),
    "/agents": tr("dostępni agenci"),
    "/cost [reset|all]": tr("zużycie tokenów i koszt (reset: liczenie od zera, all: od początku)"),
    "/new": tr("nowa rozmowa"),
    "/resume [id]": tr("wznów zapisaną rozmowę (bez id: lista)"),
    tr("/copy [all|kod]"): tr(
        "skopiuj ostatnią odpowiedź (all: całą rozmowę, kod: ostatni blok kodu)"
    ),
    "/clear": tr("wyczyść ekran (rozmowa zostaje)"),
    "/exit": tr("zakończ"),
}

ALIASES = {"/quit": "/exit", "/q": "/exit", "/h": "/help", "/?": "/help"}

KEYS_TUI = tr(
    "Enter wysyła · Shift+Enter, Ctrl+J lub \\ nowa linia · ↑↓ historia "
    "· Esc przerywa · Ctrl+O kopiuje odpowiedź · Ctrl+D wyjście"
)
COPY_HELP_TUI = tr(
    "Kopiowanie: zaznacz tekst myszą i naciśnij Ctrl+C. Ctrl+O lub "
    "/copy kopiuje ostatnią odpowiedź, /copy all całą "
    "rozmowę.\nZaznaczanie przez terminal: przytrzymaj Shift i "
    "przeciągnij myszą (Windows Terminal: potem Ctrl+Shift+C lub "
    "Enter)."
)
KEYS_PLAIN = tr(
    "Enter wysyła · \\ na końcu linii: kolejna linia · Ctrl+C przerywa "
    "odpowiedź · Ctrl+D (Windows: Ctrl+Z, Enter) lub /exit kończy"
)


@dataclass(frozen=True)
class SlashCommand:
    name: str
    arg: str


def parse(text: str) -> SlashCommand | None:
    """``/model gpt`` → ``SlashCommand("/model", "gpt")``; zwykły tekst → ``None``."""
    stripped = text.strip()
    if not stripped.startswith("/") or stripped.startswith("//"):
        return None
    head, _, rest = stripped.partition(" ")
    name = ALIASES.get(head.lower(), head.lower())
    return SlashCommand(name, rest.strip())


def known(name: str) -> bool:
    return any(key.split()[0] == name for key in COMMANDS)


def help_text(keys: str, extra: str = "") -> str:
    width = max(len(k) for k in COMMANDS)
    lines = [f"{k.ljust(width)}  {v}" for k, v in COMMANDS.items()]
    lines += [
        "",
        keys,
        tr(
            "@ścieżka dołącza plik do wiadomości (@katalog/ dołącza listę "
            'plików), @"ścieżka ze spacją" w cudzysłowie.'
        ),
        tr("Wiadomość zaczynająca się od // wysyła tekst z jednym /."),
    ]
    if extra:
        lines.append(extra)
    return "\n".join(lines)


def tools_text(session: ChatSession) -> str:
    names = session.tool_names()
    approval = set(session.approval_tools)
    marked = [f"{n} *" if n in approval else n for n in names]
    note = tr("* wymaga zatwierdzenia")
    if session.always_allowed:
        note += tr("; zatwierdzone na stałe w tej sesji: {x}").format(
            x=", ".join(sorted(session.always_allowed))
        )
    if session.always_skills:
        note += tr("; skrypty skilli zatwierdzone w tej sesji: {x}").format(
            x=", ".join(sorted(session.always_skills))
        )
    if session.always_commands:
        note += tr("; komendy zatwierdzone w tej sesji: {x}").format(
            x=", ".join(sorted(session.always_commands))
        )
    if session.read_only:
        note += tr("; tryb tylko do odczytu")
    lines = [tr("Narzędzia: {x}").format(x=", ".join(marked)), note]
    security = session.settings.security
    if security.shell.enabled:
        allow = ", ".join(security.shell.allow) or "(pusta)"
        lines.append(tr("Powłoka włączona; bez pytania: {allow}").format(allow=allow))
    for extra in security.dirs:
        mode = "zapis" if extra.write else "odczyt"
        lines.append(
            tr("Katalog {mount} ({mode}): {path}").format(
                mount=extra.mount, mode=mode, path=extra.path
            )
        )
    skills = [s.name for s in session.resolved.skills]
    if skills:
        lines.append(tr("Skille: {x}").format(x=", ".join(skills)))
    if session.registry.untrusted:
        lines.append(tr("Narzędzia projektu nie są wczytane: zaufaj katalogowi (diy tools trust)."))
    return "\n".join(lines)


def agents_text(session: ChatSession) -> str:
    from diy_agent_toolkit.core.builder import tree_lines, try_resolve

    lines = []
    for name in session.registry.agent_names():
        definition = session.registry.agent(name)
        mark = "●" if name == session.agent_name else " "
        about = definition.description or tr("(bez opisu)")
        lines.append(f"{mark} {name}  {about}")
        if definition.subagents:
            # Drzewo podagentów (F-19).
            resolved, error = try_resolve(session.registry, name)
            lines += [f"  {line}" for line in tree_lines(resolved)] if resolved else []
            if error:
                lines.append(f"    ! {error}")
    lines.append("")
    lines.append(tr("Inny agent: diy chat --agent <nazwa>. Nowy: diy new agent <nazwa>."))
    return "\n".join(lines)


def model_text(session: ChatSession) -> str:
    profiles = ", ".join(sorted(session.settings.profiles)) or tr("(brak)")
    return tr(
        "Profil: {name} · model: {model}\nProfile: {profiles}\nZmiana: "
        "/model <profil> albo /model <nazwa-modelu> (w bieżącym profilu)."
    ).format(name=session.profile.name, model=session.profile.model, profiles=profiles)


def cost_text(session: ChatSession, arg: str) -> str:
    """``/cost``: tokeny i koszt każdego profilu od resetu oraz bieżącej rozmowy (F-09)."""
    from diy_agent_toolkit.core import usage

    store = usage.shared_store(session.store.path)
    prices = session.settings.prices
    head, _, rest = arg.strip().partition(" ")
    what = head.lower()
    if what == "reset":
        profile = rest.strip() or None
        if profile is not None and profile not in session.settings.profiles:
            return tr("Nie ma profilu {profile!r}. Użycie: /cost reset [profil]").format(
                profile=profile
            )
        store.reset(profile)
        scope = (
            tr("profilu {profile}").format(profile=profile) if profile else tr("wszystkich profili")
        )
        return tr("Liczniki {scope} wyzerowane. Historia zostaje (diy cost --all).").format(
            scope=scope
        )
    if what not in ("", "all"):
        return tr("Użycie: /cost, /cost all albo /cost reset [profil].")
    rows = store.totals(all_time=what == "all")
    thread_rows = store.thread_totals(session.thread_id)
    lines = usage.report_lines(rows, prices, thread_rows=thread_rows)
    current = (session.profile.name, session.profile.model)
    if current not in {(r.profile, r.model) for r in rows}:
        when = "" if what == "all" else tr(" od ostatniego resetu")
        lines.append(
            tr(
                "Bieżący profil {current} · {current2}: brak wywołań{when} (pojawi "
                "się po pierwszej odpowiedzi modelu)."
            ).format(current=current[0], current2=current[1], when=when)
        )
    return "\n".join(lines)


def switch_model(session: ChatSession, arg: str) -> str:
    """Zmienia profil (gdy ``arg`` to nazwa profilu) albo sam model."""
    if arg in session.settings.profiles:
        session.set_profile(session.settings.profiles[arg])
    else:
        session.set_model(arg)
    from diy_agent_toolkit.core.providers import insecure_note

    text = tr("Teraz: profil {name} · model {model}").format(
        name=session.profile.name, model=session.profile.model
    )
    note = insecure_note(session.profile)
    return f"{text}\n{note}" if note else text


def thread_line(index: int, info: ThreadInfo, current: str | None = None) -> str:
    mark = "●" if info.id == current else " "
    title = info.title or tr("(bez tytułu)")
    return f"{mark} {index:>2}. {info.id}  {info.when()}  {title}"


def resolve_resume_arg(arg: str, threads: list[ThreadInfo]) -> str | None:
    """Numer z listy (1, 2, …) albo identyfikator wątku."""
    if arg.isdigit() and 1 <= int(arg) <= len(threads):
        return threads[int(arg) - 1].id
    return None


# --- /copy ---

_CODE_BLOCK = re.compile(r"^(`{3,}|~{3,})[^\n]*\n(.*?)^\1[ \t]*$", re.MULTILINE | re.DOTALL)


def _answers(messages: Sequence[Any]) -> list[str]:
    from langchain_core.messages import AIMessage

    return [
        str(m.text).strip() for m in messages if isinstance(m, AIMessage) and str(m.text).strip()
    ]


def last_answer(messages: Sequence[Any]) -> str | None:
    answers = _answers(messages)
    return answers[-1] if answers else None


def last_code_block(messages: Sequence[Any]) -> str | None:
    """Ostatni blok kodu (```…```) z odpowiedzi agenta, bez znaczników."""
    for answer in reversed(_answers(messages)):
        blocks = _CODE_BLOCK.findall(answer)
        if blocks:
            return str(blocks[-1][1]).rstrip("\n")
    return None


def transcript(messages: Sequence[Any]) -> str:
    """Cała rozmowa jako Markdown: wiadomości, odpowiedzi i wywołane narzędzia."""
    from langchain_core.messages import AIMessage, HumanMessage

    from diy_agent_toolkit.core.mentions import strip_attachments
    from diy_agent_toolkit.core.runner import ToolCall

    parts: list[str] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            parts.append(tr("## Ty") + f"\n\n{strip_attachments(str(message.text)).strip()}")
        elif isinstance(message, AIMessage):
            lines = []
            if str(message.text).strip():
                lines.append(str(message.text).strip())
            for call in message.tool_calls:
                preview = ToolCall(call["name"], dict(call.get("args") or {})).preview()
                lines.append(tr("- narzędzie: `{preview}`").format(preview=preview))
            if not lines:
                continue
            body = "\n\n".join(lines)
            # Kolejne kroki agenta (narzędzia, odpowiedź) pod jednym nagłówkiem.
            if parts and parts[-1].startswith("## Agent\n"):
                parts[-1] += "\n\n" + body
            else:
                parts.append("## Agent\n\n" + body)
    return "\n\n".join(parts) + ("\n" if parts else "")


def copy_payload(messages: Sequence[Any], arg: str) -> tuple[str | None, str]:
    """Tekst do skopiowania dla ``/copy [arg]`` i opis (albo komunikat, czemu nic)."""
    what = arg.strip().lower()
    if what in ("all", "wszystko", "całość", "calosc"):
        whole = transcript(messages)
        return (whole or None), (tr("cała rozmowa") if whole else tr("Rozmowa jest jeszcze pusta."))
    if what in ("kod", "code"):
        code = last_code_block(messages)
        return code, (tr("ostatni blok kodu") if code else tr("W odpowiedziach nie ma bloku kodu."))
    if what:
        return None, tr("Użycie: /copy, /copy all albo /copy kod.")
    text = last_answer(messages)
    return text, (tr("ostatnia odpowiedź") if text else tr("Nie ma jeszcze odpowiedzi agenta."))


def copied_note(label: str, text: str, system: bool) -> str:
    where = tr("do schowka") if system else tr("przez terminal (OSC 52)")
    return tr("Skopiowano {where}: {label}, znaki: {text}.").format(
        where=where, label=label, text=len(text)
    )
