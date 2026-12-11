# Zmiany / Changelog

Format: [Keep a Changelog](https://keepachangelog.com/pl/1.1.0/), wersjonowanie semantyczne.

## [Unreleased]

### Dokumentacja
- Plan wydania 1.1: zagnieżdżeni podagenci (F-19) oraz `read_only` i `approve` z pliku podagenta (F-23).
- Plan wydania 1.1: izolacja skilli (F-43), czyli pole `skills` ogranicza odczyt plików skilli, a nie tylko ich listę.
- `docs/plan.md`: `write_todos` nie jest wbudowanym narzędziem deepagents; listę zadań dodaje toolkit przez `TodoListMiddleware`.

## [1.0.0] - 2026-12

Pierwsze wydanie. Działa na Windows, macOS i Linux z Pythonem 3.11–3.14, instaluje się z czystego wheela `py3-none-any` bez kompilacji i zewnętrznych programów.

### Czat w terminalu
- `diy`: pełnoekranowy czat (Textual) ze strumieniowaniem, Markdownem, krokami agenta i listą zadań; zatwierdzanie zapisu plików i komend z podglądem diffu; polecenia `/help`, `/model`, `/tools`, `/agents`, `/new`, `/resume`, `/copy`, `/clear`, `/exit`; `@ścieżka` z podpowiedziami; kopiowanie do schowka; zapis i wznawianie rozmów; tryb liniowy `--plain`.

### Modele i konfiguracja
- Dostawcy: OpenAI, serwery zgodne z API OpenAI (Ollama, LM Studio, vLLM), Anthropic, Mistral AI (`[mistral]`).
- `diy init` (kreator z testem połączenia), profile w `config.toml`, klucze w `.env`.
- Praca za proxy firmowym: `[network]`, login i hasło w `.env`, certyfikaty systemowe lub plik CA.
- `diy doctor`: diagnostyka instalacji, konfiguracji, kluczy, sieci i połączenia z modelem.

### Własne narzędzia i agenci
- Narzędzia `@tool` w `.diy/tools/`, skille (`SKILL.md`), agenci w TOML, serwery MCP jako narzędzia (`[mcp]`).
- `diy new tool|skill|agent|flow`, także z opisu słownego (agent-konstruktor pisze kod i testy).
- `diy tools list|test|trust|log`; zaufanie do katalogu projektu przed wczytaniem jego kodu.
- `read_pdf` (`[pdf]`): PDF jako Markdown z tabelami, także dla modeli bez obsługi PDF.

### Automatyzacje
- Przepływy YAML i Python (`@flow`): kroki `tool`, `agent`, `python`, `when`, `for_each`, `retry`, `on_error`; `diy run plik.yaml --input`; zgody w pliku; log każdego przebiegu; `diy flow validate|show|list|runs|schedule`.
- `diy run`: zadanie bez czatu, wynik tekstowy lub JSON, kody wyjścia dla skryptów.

### Serwer MCP
- `diy mcp`: przepływy i narzędzia jako narzędzia MCP na stdio lub HTTPS z tokenem (`--http`, certyfikat z lokalnego CA lub własny), elicitation, postęp, `diy mcp config` dla Claude Desktop, VS Code, Cursora i Claude Code.

### Bezpieczeństwo
- Agent widzi tylko katalog roboczy (plus `[access]` / `--add-dir`), nigdy `.env`; komendy powłoki wyłączone domyślnie, lista dozwolonych, bez kluczy w środowisku komend; dziennik wywołań narzędzi.

### Dokumentacja
- README po polsku i angielsku, samouczek ([PL](docs/samouczek.md), [EN](docs/tutorial.md)), przykład [examples/kursy-walut](examples/kursy-walut/).
