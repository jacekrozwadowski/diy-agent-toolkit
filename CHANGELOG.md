# Zmiany / Changelog

Format: [Keep a Changelog](https://keepachangelog.com/pl/1.1.0/), wersjonowanie semantyczne.

## [Unreleased]

## [1.3.0] - 2026-12-17

Czwarte wydanie: pluginy w układzie Claude Code z narzędziami Pythona, przepływami i zależnościami (`diy plugins`). Pierwszy zestaw pluginów to repozytorium diy-tools. Bez zmian niezgodnych wstecz: `config.toml`, `.env`, agenci, narzędzia, skille i przepływy z 1.2.0 działają bez zmian; bez nowych zależności i dodatków. Poprawki trafią do kolejnych wydań 1.3.x.

Fourth release: Claude Code-layout plugins with Python tools, flows and dependencies (`diy plugins`). No breaking changes: everything from 1.2.0 keeps working; no new dependencies or extras.

### Aktualizacja / Upgrade
- `pip install --upgrade diy_agent_toolkit-1.3.0-py3-none-any.whl` (z dodatkami jak wcześniej, np. `"...whl[mcp,pdf,keyring]"`).
- Pluginy instaluje `diy plugins add <źródło>` (np. `--plugin jira-testy` z repozytorium diy-tools), zależności ich narzędzi `diy plugins deps <plugin>`. `diy doctor` pokazuje zainstalowane pluginy i brakujące zależności.
- Plugin zainstalowany w projekcie (bez `-g`) uruchamia swój kod dopiero w zaufanym katalogu (`diy tools trust`).

### Pluginy / Plugins
- `diy plugins add <źródło>` (F-29) instaluje pluginy w układzie Claude Code: skille (`skills/`), agentów (`agents/*.md` w formacie Claude Code albo `agents/*.toml`) i serwery MCP (`.mcp.json`), a do tego rozszerzenia toolkitu: narzędzia `tools/*.py`, przepływy `flows/` i zależności `requirements.txt`. Źródła jak w `diy skills add` (GitHub bez gita, git, `.zip`, katalog); repozytorium z `.claude-plugin/marketplace.json` daje wybór `--plugin`/`--all`. `--link` podpina katalog bez kopiowania (zmiany widać od razu), `-g` instaluje do `~/.diy/plugins/`. Nowe polecenia `diy plugins list`, `remove`, `update` i `deps` (zależności do `~/.diy/plugin-deps/<plugin>`, tylko gotowe wheele). Każdy plugin ma własny pakiet Pythona dla `tools/` (import względny `from ._client import ...`), a katalog narzędzi trafia na koniec `sys.path`, więc plik pluginu nie zasłoni pakietu z PyPI. Komendy, hooki, serwery LSP i `bin/` Claude Code są pomijane z ostrzeżeniem. Kod pluginów projektu działa tylko w zaufanym katalogu; błędy pluginów trafiają do ostrzeżeń `diy tools list` i `diy doctor`.
- Serwery MCP: `${ZMIENNA:-domyślna}` w konfiguracji.
- `diy plugins add <source>` (F-29) installs Claude Code-layout plugins (skills, `.md`/`.toml` agents, `.mcp.json`) plus toolkit extensions: `tools/*.py` tools, `flows/` and `requirements.txt`. Sources as in `diy skills add`, marketplace repositories with `--plugin`/`--all`, `--link` for live work, `-g` for `~/.diy/plugins/`. New `diy plugins list|remove|update|deps`. Each plugin's tools get their own Python package. Unsupported Claude Code components are skipped with a warning; project plugin code needs a trusted directory. MCP config supports `${VAR:-default}`.

## [1.2.0] - 2026-12-16

Trzecie wydanie: wyłączanie weryfikacji certyfikatu HTTPS w profilu, skille zgodne ze standardem Agent Skills (agentskills.io) z instalacją `diy skills add`, skrypty skilli z własnymi zależnościami i zawężanie narzędzi przez `allowed-tools`. Bez zmian niezgodnych wstecz: dotychczasowe `config.toml`, `.env`, agenci, narzędzia, skille i przepływy z 1.1.0 działają bez zmian. Nowe pole profilu `verify_ssl` i sekcja `[skills]` są opcjonalne; bez nowych zależności i dodatków.

Third release: per-profile switch to turn off HTTPS certificate verification, Agent Skills (agentskills.io) compliant skills with `diy skills add`, skill scripts with their own dependencies and tool narrowing via `allowed-tools`. No breaking changes: `config.toml`, `.env`, agents, tools, skills and flows from 1.1.0 keep working.

### Aktualizacja / Upgrade
- `pip install --upgrade diy_agent_toolkit-1.2.0-py3-none-any.whl` (z dodatkami jak wcześniej, np. `"...whl[mcp,pdf,keyring]"`). Po aktualizacji `diy doctor` pokazuje m.in. skille niezgodne ze standardem, brakujące zależności skryptów skilli i profile z `verify_ssl = false`.
- Skille z 1.0/1.1 działają dalej. Jeśli `diy tools list` oznacza skill `!`, `diy skills check` pokaże, co poprawić (najczęściej `_` w nazwie zamiast `-`).
- Agent, którego skille mają katalog ze skryptami, dostaje nowe narzędzie `run_skill_script`; w czacie każde uruchomienie czeka na zgodę, a w `diy run` i przepływach skrypty działają tylko po wpisaniu skilla do `[skills] allow` albo `approve: [run_skill_script]`. `[skills] scripts = false` wyłącza skrypty całkowicie.
- Skill z polem `allowed-tools` zawęża narzędzia agenta po przeczytaniu jego `SKILL.md` (F-28). Jeśli agent nagle dostaje odmowę narzędzia przy pracy ze skillem, dopisz to narzędzie do `allowed-tools` albo usuń to pole.

### Sieć / Network
- Pole profilu `verify_ssl = false` (F-37) wyłącza weryfikację certyfikatu HTTPS serwera modelu tylko dla tego profilu, np. dla firmowego LiteLLM z certyfikatem self-signed. Działa u wszystkich dostawców (`openai`, `openai-compatible`, `anthropic`, `mistral`) i razem z proxy z `[network]`; pozostałe profile, narzędzia, serwery MCP i przepływy dalej sprawdzają certyfikaty. Ostrzeżenie przy starcie (stderr w `diy run`, przepływach i serwerze MCP; ekran startowy czatu i `/model`) i w `diy doctor`. Dozwolone tylko w `~/.diy/config.toml`: plik projektu nie może wyłączyć weryfikacji. Podpowiedź przy błędzie certyfikatu wspomina tę opcję jako ostateczność.
- Profile field `verify_ssl = false` (F-37) turns off HTTPS certificate verification of the model server for that profile only (e.g. a company LiteLLM with a self-signed certificate). Works with all providers and with the `[network]` proxy; startup and `diy doctor` warnings; allowed only in the user config.

### Skille / Skills
- Zgodność ze standardem Agent Skills (agentskills.io, F-24): nazwa skilla jak w specyfikacji (małe litery, także polskie, cyfry i myślniki; bez `--` i myślnika na początku lub końcu; do 64 znaków), pola opcjonalne `license`, `compatibility`, `metadata` i `allowed-tools` są wczytywane. Skille, które łamią standard (np. `_` w nazwie, pola spoza specyfikacji, za długi opis), działają dalej, ale `diy tools list` oznacza je `!`, a `diy doctor` pokazuje ostrzeżenie. Nowe polecenie `diy skills check [katalog]` pokazuje niezgodności i podpowiada poprawną nazwę. Szablon `diy new skill` ma zakomentowane pola opcjonalne, a agent-konstruktor poprawia skill, dopóki nie jest w pełni zgodny.
- `diy skills add <źródło>` (F-25) instaluje skille z repozytorium GitHub (archiwum zip przez HTTPS z proxy z `[network]`, bez programu git; `--ref`, `--path`, adresy `…/tree/<gałąź>/<ścieżka>`), z archiwum `.zip` (plik lub adres), z katalogu albo z innego repozytorium git (wymaga programu git). Pokazuje zgodność ze standardem, licencję i skrypty każdego skilla i pyta o potwierdzenie (`--yes`); `--skill`/`--all` wybiera skille, `-g` instaluje do `~/.diy/skills/`, `--force` nadpisuje, `--strict` odrzuca skille niezgodne ze standardem. Archiwa są rozpakowywane bez ścieżek `..`, ścieżek bezwzględnych i dowiązań, z limitem rozmiaru. Obok `SKILL.md` zapisuje `.diy-source.json`.
- Agent Skills standard compliance (F-24): spec-compliant skill names, optional `license`, `compatibility`, `metadata` and `allowed-tools` fields; non-compliant skills keep working with warnings in `diy tools list` and `diy doctor`; new `diy skills check`. `diy skills add <source>` (F-25) installs skills from GitHub (zip over HTTPS, no git needed), `.zip` files or URLs, directories and other git repositories, with a preview, a confirmation and safe unpacking.
- Skrypty skilli (F-26): agent uruchamia skrypty ze swoich skilli (np. `scripts/fill_form.py` skilla `pdf`) nowym narzędziem `run_skill_script`, bez powłoki, w katalogu roboczym, bez kluczy API, tokenów i haseł w środowisku i z limitem czasu. W czacie każde uruchomienie czeka na zgodę, a „zawsze” zatwierdza skrypty tego skilla do końca sesji. W `diy run` działają tylko skille z `[skills] allow`, w przepływie zgodę daje `approve: [run_skill_script]`. Nowa sekcja `[skills]` (`scripts`, `allow`, `timeout`) w `~/.diy/config.toml`; plik projektu może tylko wyłączyć skrypty. Narzędzie dostaje tylko agent, którego skille mają skrypty.
- Zależności skryptów skilli (F-27): toolkit czyta `requirements.txt` skilla i importy w jego plikach `.py` (bez uruchamiania kodu). Nowe polecenie `diy skills deps [skill]` instaluje brakujące pakiety do `~/.diy/skill-deps/<skill>` (`pip install --target`, tylko gotowe wheele, proxy i certyfikaty z `[network]`; bez pip w środowisku używa `uv pip`). Ten katalog widzą tylko skrypty tego skilla i komendy powłoki agenta z tym skillem, więc środowisko toolkitu zostaje nietknięte; agent nie instaluje pakietów sam, tylko podaje polecenie `diy skills deps`; usunięcie katalogu usuwa zależności. Braki pokazują `diy skills add`, `diy doctor` i komunikat narzędzia przy `ModuleNotFoundError`.
- `allowed-tools` zawęża narzędzia (F-28): gdy agent w bieżącym zadaniu przeczyta `SKILL.md` skilla z tym polem, do następnej wiadomości użytkownika może użyć tylko narzędzi z listy oraz narzędzi do czytania plików, `write_todos` i `run_skill_script`; inne wywołanie dostaje odmowę (w czacie bez pytania o zgodę). Nazwy z Claude Code (`Read`, `Write`, `Edit`, `Bash(...)`, `Glob`, `Grep`, `Task`) są tłumaczone na narzędzia toolkitu. Skill bez `allowed-tools` niczego nie zawęża.
- Skill scripts (F-26): the agent runs scripts of its skills with the new `run_skill_script` tool (no shell, workspace as current directory, no API keys in the environment, time limit); approval in chat ("always" = this skill for the session), `[skills] allow` without a human, `approve: [run_skill_script]` in flows. Skill dependencies (F-27): `diy skills deps` installs missing packages (from `requirements.txt` and imports) as prebuilt wheels into `~/.diy/skill-deps/<skill>`, visible only to that skill's scripts; `diy skills add` and `diy doctor` report what is missing. `allowed-tools` (F-28) narrows the agent's tools while it works with a skill.

## [1.1.0] - 2026-12-12

Drugie wydanie: kalkulator kosztów, klucze w systemowym magazynie haseł, interfejs po angielsku, zagnieżdżeni podagenci z własnymi uprawnieniami, izolacja skilli i testy na modelu lokalnym. Bez zmian niezgodnych wstecz: dotychczasowe `config.toml`, `.env`, agenci, narzędzia i przepływy z 1.0.0 działają bez zmian. Nowe sekcje konfiguracji (`[agents]`, `[prices."<model>"]`, `[ui]`) i dodatek `[keyring]` są opcjonalne.

Second release: cost calculator, keys in the system keyring, English interface, nested subagents with their own permissions, skill isolation and local model tests. No breaking changes: `config.toml`, `.env`, agents, tools and flows from 1.0.0 keep working.

### Aktualizacja / Upgrade
- `pip install --upgrade diy_agent_toolkit-1.1.0-py3-none-any.whl` (z dodatkami jak wcześniej, np. `"...whl[mcp,pdf,keyring]"`). Po aktualizacji `diy doctor` sprawdza m.in. magazyn haseł i drzewo podagentów.
- Na systemie innym niż polski interfejs przełącza się na angielski; `DIY_LANG=pl` albo `[ui] lang = "pl"` w `~/.diy/config.toml` zostawia polski.
- Agent z polem `skills` nie czyta już plików cudzych skilli (F-43). Jeśli agent korzystał z takich plików, dopisz te skille do jego pola `skills`.

### Model lokalny / Local model
- Testy na modelu lokalnym bez GPU: atrapa Ollamy (`tests/fake_ollama.py`) odpowiada w formacie Ollamy (strumień, wywołania narzędzi w jednym fragmencie, pole `reasoning`, błąd 404 dla niepobranego modelu), więc testy w CI sprawdzają wbudowany profil `ollama`, brak klucza, strumieniowanie, licznik tokenów i `diy cost`, omijanie proxy firmowego, `diy doctor` i `diy init`. Testy z prawdziwą Ollamą: `pytest -m local` (bez niej pomijane).
- README (PL/EN): Ollama w Dockerze na samym procesorze (`OLLAMA_CONTEXT_LENGTH=16384`, bo domyślne okno 4096 tokenów bez GPU nie mieści opisu narzędzi agenta), lista małych modeli do prób, `timeout` i `temperature` w profilu.
- Zepsuty JSON argumentów narzędzia (częsty u małych modeli) wraca do modelu jako błąd z prośbą o poprawkę, najwyżej 3 razy w zadaniu. Wcześniej agent kończył pracę z pustą odpowiedzią.
- Licznik tokenów w czacie i `/cost` działają też przy strumieniowaniu z serwerów zgodnych z OpenAI (Ollama, LM Studio, vLLM): toolkit prosi o `stream_options.include_usage`. Nowe pole profilu `stream_usage = false` wyłącza to dla serwera, który go nie obsługuje.
- Czytelniejsze błędy dla modelu lokalnego: „serwer nie odpowiada” z poleceniem `docker start ollama` i „brak modelu” z poleceniem `ollama pull`.
- Local model tests without a GPU (a fake Ollama server in CI, `pytest -m local` for a real one), Ollama-in-Docker instructions, repair of broken tool-call JSON, token usage in streaming for OpenAI-compatible servers (`stream_usage`), clearer local-server errors.

### Interfejs po angielsku / English interface
- Interfejs po polsku albo po angielsku (F-36): pomoc i komunikaty wszystkich poleceń, czat (TUI i `--plain`), `diy doctor`, błędy i podpowiedzi, przepływy, serwer MCP, prompty agenta i agenta-konstruktora oraz szablony `diy new` (`templates/en/`). Język wybierany kolejno: zmienna `DIY_LANG` (`pl`, `en`, `auto`), sekcja `[ui] lang` w `~/.diy/config.toml`, język systemu (polski system daje polski interfejs, każdy inny angielski). Teksty w kodzie zostają po polsku w `tr()`, tłumaczenia w `locales/en.py`; test sprawdza, że każdy tekst ma tłumaczenie z tymi samymi wstawkami. Bez nowych zależności.
- English or Polish user interface (F-36), chosen by `DIY_LANG`, `[ui] lang` in `~/.diy/config.toml` or the system language.

### Klucze w magazynie haseł
- Dodatek `[keyring]` (F-35): klucze API oraz login i hasło do proxy w systemowym magazynie haseł (Menedżer poświadczeń Windows, Pęk kluczy macOS, Secret Service w Linuksie). Kolejność odczytu: zmienna środowiskowa, `.env`, magazyn haseł; dotychczasowe pliki `.env` działają bez zmian. `diy init` pyta, gdzie zapisać klucz (`--store keyring|env`; z `--yes` domyślnie `.env`). Nowe polecenie `diy keys` (lista ze źródłem i użyciem, bez wartości; `set`, `move --to keyring|env`, `delete`). `diy doctor` pokazuje stan magazynu oraz źródło klucza i hasła do proxy. Gdy magazyn jest niedostępny (np. cron), komunikat o brakującym kluczu podpowiada przeniesienie go do `.env`; `DIY_KEYRING=0` wyłącza odczyt z magazynu.

### Kalkulator kosztów
- `/cost` w czacie i `diy cost` (F-09): tokeny wejścia, wyjścia i z cache oraz koszt w USD, osobno dla każdego profilu i modelu, a w czacie także dla bieżącej rozmowy. Zapis każdego wywołania modelu (czat, `diy run`, przepływy, serwer MCP, podagenci, `diy new --opis`) w `~/.diy/threads.sqlite` (tabela `diy_usage`: czas, dzień, wątek, źródło, profil, model, tokeny). Ceny w `config.toml` w sekcji `[prices."<model>"]` (`input`, `output`, `cache_read`, `cache_write`, USD za 1 mln tokenów), bez wbudowanej tabeli cen. Gdy serwer nie podaje zużycia, wynik to „brak danych”, a nie zero. Reset liczników `/cost reset [profil]` i `diy cost reset [-p profil]`: koszt liczony od resetu, historia zostaje (`diy cost --all`, `/cost all`); `diy cost --json` dla skryptów.

### Podagenci i skille
- Zagnieżdżeni podagenci (F-19): podagent może mieć własnych podagentów (A → A1 → A1a). Każdy poziom to pełny agent (`CompiledSubAgent` deepagents) z własnymi narzędziami, skillami, modelem, dziennikiem i zgodami w czacie. Cykl w definicjach i zbyt głębokie zagnieżdżenie to błąd konfiguracji ze wskazaniem ścieżki. Nowa sekcja `[agents]`: `max_depth` (domyślnie 3) i `max_steps` (limit kroków podagenta, domyślnie 100). Kroki podagentów w czacie z wcięciem według poziomu, drzewo podagentów w `/agents` i `diy tools list` (także `--json`), cykle i głębokość w `diy doctor`. Zgody przepływu (`approve`) obowiązują na każdym poziomie.
- Uprawnienia podagenta z jego pliku (F-23): `read_only` i `approve` z definicji podagenta działają na jego narzędzia; `read_only` i zgody agenta wywołującego obowiązują też podagentów, więc podagent nigdy nie ma szerszych uprawnień.
- Izolacja skilli (F-43): agent z polem `skills` czyta tylko pliki swoich skilli we wszystkich narzędziach plikowych (`ls`, `read_file`, `glob`, `grep`, `read_pdf`), także przez `.diy/skills/` w workspace, katalogi z `[access]` i trasy skilli innych agentów. Ścieżki sprawdzane po rozwiązaniu `..` i symlinków, na Windows bez wielkości liter. Przy włączonej powłoce to nie jest izolacja (opisane w README).

### CI
- Test instalacji wheela uruchamia polecenia z polskim interfejsem (`DIY_LANG=pl`) i sprawdza angielskie szablony `diy new`.

### Dokumentacja
- Plan wydania 1.1: zagnieżdżeni podagenci (F-19) oraz `read_only` i `approve` z pliku podagenta (F-23).
- Plan wydania 1.1: izolacja skilli (F-43), czyli pole `skills` ogranicza odczyt plików skilli, a nie tylko ich listę.
- `docs/plan.md`: `write_todos` nie jest wbudowanym narzędziem deepagents; listę zadań dodaje toolkit przez `TodoListMiddleware`.

## [1.0.0] - 2026-12-11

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
