# DIY Agent Toolkit

> **Status: etap 0 (fundament).** Jest szkielet pakietu i polecenie `diy --version`. Poniższe polecenia opisują planowane użycie wersji 1.0 i mogą się zmienić. Nazwa pakietu `diy-agent-toolkit` i polecenia `diy` są robocze.

DIY Agent Toolkit to zestaw narzędziowy w Pythonie do szybkiego tworzenia **własnych narzędzi opartych o agentów LLM** na własnym komputerze. Bazuje na [LangChain](https://docs.langchain.com/), [LangGraph](https://www.langchain.com/langgraph) i [deepagents](https://pypi.org/project/deepagents/), a pracuje się z nim w terminalu, w stylu Claude Code.

## Główne funkcje (plan 1.0)

- **CLI w stylu Claude Code**: interaktywny czat w terminalu (Textual) ze strumieniowaniem odpowiedzi, podglądem kroków agenta, zatwierdzaniem ryzykownych operacji z podglądem diffu i poleceniami `/help`, `/model`, `/resume` itd.
- **Własne narzędzia**: funkcja Pythona z dekoratorem `@tool` w katalogu `tools/`, skill (katalog z `SKILL.md`) albo zewnętrzny serwer MCP. Szkielety tworzy `diy new`, a agent-konstruktor potrafi napisać narzędzie z opisu słownego.
- **Własni agenci**: definicja agenta (prompt, model, narzędzia, podagenci, uprawnienia) w pliku TOML, bez pisania kodu.
- **Automatyzacje w plikach przepływów**: przepływ w YAML (lub w Pythonie z `@flow`) łączący kroki stałe z krokami agenta, uruchamiany bez TUI, także z crona lub Harmonogramu zadań Windows, z logiem każdego przebiegu.
- **Serwer MCP**: `diy mcp` wystawia przepływy i narzędzia jako narzędzia MCP dla Claude Desktop, VS Code, Cursora i innych klientów.
- **Instalacja z wheela**: czysty wheel `py3-none-any`; wystarczy Python 3.11+, bez kompilacji, Node.js, Dockera i innych programów.
- **Modele**: pierwszy dostawca to OpenAI oraz serwery zgodne z jego API (LM Studio, vLLM, Ollama), więc działa z chmurą i z modelem lokalnym.

## Howto (planowane użycie)

### 1. Instalacja

```bash
pip install diy-agent-toolkit
# albo z pobranego pliku wheel:
pip install diy_agent_toolkit-1.0.0-py3-none-any.whl
# dodatki opcjonalne, np. klienci MCP i modele lokalne:
pip install "diy-agent-toolkit[mcp,ollama]"
```

Można też użyć `pipx install` lub `uv tool install`.

### 2. Konfiguracja OpenAI

```bash
diy init
```

Kreator pyta o dostawcę i klucz API, a na koniec testuje połączenie. Klucz można też podać w pliku `.env` lub w zmiennej środowiskowej:

```bash
# .env w katalogu projektu
OPENAI_API_KEY=sk-...
```

Dla serwera zgodnego z API OpenAI (np. LM Studio lub Ollama) w profilu w `~/.diy/config.toml` ustawia się adres serwera i nazwę modelu. `diy doctor` sprawdza Pythona, zależności, klucze i połączenie z modelem.

### 3. Czat z agentem

```bash
cd moj-projekt
diy
```

Otwiera interaktywny czat w bieżącym katalogu (workspace). Agent widzi tylko ten katalog, a zapis plików i komendy wymagają Twojej zgody.

### 4. Własne narzędzie

```bash
diy new tool kurs_walut     # szkielet narzędzia z przykładem i testem
diy new skill raport        # szkielet skilla (SKILL.md)
diy new agent analityk      # plik agenta TOML
diy new flow raport-dzienny # szkielet pliku przepływu
diy tools test kurs_walut   # sprawdzenie narzędzia bez modelu
```

Nowe narzędzie w `tools/` jest wykrywane automatycznie przy następnym uruchomieniu `diy`.

### 5. Zadania i automatyzacje bez czatu

```bash
diy run analityk "Podsumuj pliki CSV w katalogu dane/"   # jedno zadanie dla agenta
diy run raport-dzienny.yaml --input data=2026-12-05      # przepływ z parametrami
diy flow validate raport-dzienny.yaml                    # sprawdzenie bez uruchamiania
diy flow schedule raport-dzienny.yaml                    # gotowy wpis crontab lub schtasks
diy flow runs                                            # historia przebiegów
```

Przy sukcesie kod wyjścia to 0, więc przepływ nadaje się do crona i Harmonogramu zadań.

### 6. Serwer MCP

```bash
diy mcp                       # serwer MCP na stdio, uruchamiany przez klienta
diy mcp config claude-desktop # gotowy fragment konfiguracji klienta
```

Wklej wypisany fragment do konfiguracji Claude Desktop, VS Code lub Cursora, a Twoje przepływy i narzędzia pojawią się w kliencie jako narzędzia MCP.

## Rozwój

Wymagany Python 3.11 lub nowszy.

```bash
python -m venv .venv
lub
py -3.13 -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"

pytest --cov          # testy
ruff check .          # lint
ruff format .         # formatowanie
mypy                  # typy
python -m build       # wheel i sdist w dist/
```

CI (GitHub Actions) uruchamia lint, testy na Windows, macOS i Linux (Python 3.11 i 3.14), buduje wheel, sprawdza, że jest czysty (`py3-none-any`), i instaluje go w czystym środowisku na każdym systemie.

**Zmiana nazwy polecenia.** Robocza nazwa `diy` jest w dwóch miejscach: klucz w `[project.scripts]` w `pyproject.toml` i stała `COMMAND_NAME` w `src/diy_agent_toolkit/__init__.py` (test pilnuje, żeby były zgodne). W CI nazwa występuje jeszcze w kroku instalacji wheela w `.github/workflows/ci.yml`.

## Dokumentacja

- [docs/plan.md](docs/plan.md): cel i zakres, stan technologii, architektura, etapy prac (ok. 13 tygodni do wersji 1.0), ryzyka i otwarte pytania.
- [docs/wymagania.md](docs/wymagania.md): wymagania funkcjonalne (F-01..F-66) i niefunkcjonalne (N-01..N-33).

## Licencja

Proponowana licencja: MIT (do potwierdzenia).
