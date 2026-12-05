"""Polecenia z ukośnikiem (F-05), wspólne dla TUI i trybu liniowego."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from diy_agent_toolkit.core.session import ChatSession
    from diy_agent_toolkit.core.threads import ThreadInfo

COMMANDS: dict[str, str] = {
    "/help": "ta pomoc",
    "/model [nazwa]": "pokaż model albo zmień: nazwa profilu lub modelu",
    "/tools": "narzędzia agenta (* = wymaga zatwierdzenia)",
    "/agents": "dostępni agenci",
    "/new": "nowa rozmowa",
    "/resume [id]": "wznów zapisaną rozmowę (bez id: lista)",
    "/clear": "wyczyść ekran (rozmowa zostaje)",
    "/exit": "zakończ",
}

ALIASES = {"/quit": "/exit", "/q": "/exit", "/h": "/help", "/?": "/help"}

KEYS_TUI = (
    "Enter wysyła · Shift+Enter, Ctrl+J lub \\ nowa linia · ↑↓ historia · "
    "Esc przerywa · Ctrl+D wyjście"
)
KEYS_PLAIN = (
    "Enter wysyła · \\ na końcu linii: kolejna linia · Ctrl+C przerywa odpowiedź · "
    "Ctrl+D (Windows: Ctrl+Z, Enter) lub /exit kończy"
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


def help_text(keys: str) -> str:
    width = max(len(k) for k in COMMANDS)
    lines = [f"{k.ljust(width)}  {v}" for k, v in COMMANDS.items()]
    lines += [
        "",
        keys,
        "@ścieżka dołącza plik do wiadomości (@katalog/ dołącza listę plików), "
        '@"ścieżka ze spacją" w cudzysłowie.',
        "Wiadomość zaczynająca się od // wysyła tekst z jednym /.",
    ]
    return "\n".join(lines)


def tools_text(session: ChatSession) -> str:
    names = session.tool_names()
    approval = set(session.approval_tools)
    marked = [f"{n} *" if n in approval else n for n in names]
    note = "* wymaga zatwierdzenia"
    if session.always_allowed:
        note += f"; zatwierdzone na stałe w tej sesji: {', '.join(sorted(session.always_allowed))}"
    if session.read_only:
        note += "; tryb tylko do odczytu"
    lines = [f"Narzędzia: {', '.join(marked)}", note]
    skills = [s.name for s in session.resolved.skills]
    if skills:
        lines.append(f"Skille: {', '.join(skills)}")
    if session.registry.untrusted:
        lines.append("Narzędzia projektu nie są wczytane: zaufaj katalogowi (diy tools trust).")
    return "\n".join(lines)


def agents_text(session: ChatSession) -> str:
    lines = []
    for name in session.registry.agent_names():
        definition = session.registry.agent(name)
        mark = "●" if name == session.agent_name else " "
        about = definition.description or "(bez opisu)"
        lines.append(f"{mark} {name}  {about}")
    lines.append("")
    lines.append("Inny agent: diy chat --agent <nazwa>. Nowy: diy new agent <nazwa>.")
    return "\n".join(lines)


def model_text(session: ChatSession) -> str:
    profiles = ", ".join(sorted(session.settings.profiles)) or "(brak)"
    return (
        f"Profil: {session.profile.name} · model: {session.profile.model}\n"
        f"Profile: {profiles}\n"
        "Zmiana: /model <profil> albo /model <nazwa-modelu> (w bieżącym profilu)."
    )


def switch_model(session: ChatSession, arg: str) -> str:
    """Zmienia profil (gdy ``arg`` to nazwa profilu) albo sam model."""
    if arg in session.settings.profiles:
        session.set_profile(session.settings.profiles[arg])
    else:
        session.set_model(arg)
    return f"Teraz: profil {session.profile.name} · model {session.profile.model}"


def thread_line(index: int, info: ThreadInfo, current: str | None = None) -> str:
    mark = "●" if info.id == current else " "
    title = info.title or "(bez tytułu)"
    return f"{mark} {index:>2}. {info.id}  {info.when()}  {title}"


def resolve_resume_arg(arg: str, threads: list[ThreadInfo]) -> str | None:
    """Numer z listy (1, 2, …) albo identyfikator wątku."""
    if arg.isdigit() and 1 <= int(arg) <= len(threads):
        return threads[int(arg) - 1].id
    return None
