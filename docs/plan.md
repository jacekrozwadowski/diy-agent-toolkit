# DIY Agent Toolkit: plan działania

4 grudnia 2026

> Źródło: dokument referencyjny „DIY Agent Toolkit: plan działania i wymagania systemu” (https://claude.ai/artifact/7tqLRsg77gCdszYu12tFtq), stan z 9 grudnia 2026.

Wymagania funkcjonalne (F-xx) i niefunkcjonalne (N-xx): zob. [wymagania.md](wymagania.md).

## 1. Cel i zakres

DIY Agent Toolkit to instalowany jednym poleceniem `pip install` pakiet w Pythonie, który pozwala na własnym komputerze w kilka minut zbudować, uruchomić i rozwijać własne narzędzia oparte o agentów LLM. Pracuje się z nim w terminalu, w stylu Claude Code: rozmowa z agentem, podgląd jego kroków, zatwierdzanie zmian.

**W zakresie (wersja 1.0):**

- Interaktywny czat terminalowy (TUI) z agentem zbudowanym na deepagents i LangGraph.
- Tworzenie własnych narzędzi trzema drogami: funkcja w Pythonie, katalog skilla (SKILL.md), serwer MCP.
- Definiowanie własnych agentów i podagentów w pliku konfiguracyjnym, bez pisania kodu.
- Generowanie szkieletu nowego narzędzia lub agenta poleceniem (scaffold), także z pomocą samego agenta.
- Automatyzacje: pliki przepływów (YAML lub Python) łączące kroki stałe z krokami agenta, uruchamiane bez TUI, także z crona lub Harmonogramu zadań Windows.
- Serwer MCP (`diy mcp`: stdio, a także streamable HTTP po HTTPS z tokenem) wystawiający przepływy i narzędzia jako gotowe zadania dla Claude Desktop, VS Code i Cursora.
- Wybór dostawcy modelu w konfiguracji (chmura lub model lokalny).

**Poza zakresem 1.0:** interfejs webowy i desktopowy, praca wieloosobowa, hosting w chmurze, własny sklep z narzędziami, trenowanie modeli.

**Słownik pojęć**

| Pojęcie | Znaczenie w tym projekcie |
| --- | --- |
| Narzędzie (tool) | Funkcja, którą agent może wywołać, np. „pobierz kurs walut”. |
| Skill | Katalog z plikiem SKILL.md: instrukcje i skrypty ładowane przez agenta, gdy są potrzebne. |
| Agent | Model LLM + prompt systemowy + zestaw narzędzi i skilli, uruchamiany jako graf LangGraph. |
| Podagent | Agent wywoływany przez innego agenta narzędziem `task`, z własnym kontekstem. |
| Workspace | Katalog projektu użytkownika, w którym agent czyta i pisze pliki. |
| Profil | Nazwany zestaw ustawień: dostawca, model, uprawnienia. |
| Wątek (thread) | Zapisana rozmowa, którą można wznowić. |

## 2. Stan technologii (sprawdzony 4 grudnia 2026)

Cały potrzebny stos jest dziś dostępny jako gotowe wheele na Windows, macOS i Linux dla Pythona 3.11 do 3.14, więc wymóg „bez kompilacji” jest wykonalny. Sprawdziłem to, pobierając pełne drzewo zależności z flagą `--only-binary=:all:` dla platform win_amd64, macosx_11_0_arm64 i manylinux2014_x86_64: 75 paczek, około 25 MB, ani jednej do kompilacji.

| Biblioteka | Wersja na PyPI | Python | Rola w projekcie |
| --- | --- | --- | --- |
| [deepagents](https://pypi.org/project/deepagents/) | 0.7.44 | 3.11+ | Rdzeń agenta: planowanie, pliki, podagenci, skille, pamięć |
| [langgraph](https://pypi.org/project/langgraph/) | 1.2.25 | 3.10+ | Graf wykonania, checkpointy, przerwania (human-in-the-loop) |
| [langchain](https://pypi.org/project/langchain/) | 1.5.2 | 3.11+ | Integracje modeli i narzędzi, adapter MCP |
| [langchain-core](https://pypi.org/project/langchain-core/) | 1.9.0 | 3.11+ | Interfejsy narzędzi i modeli |
| [textual](https://pypi.org/project/textual/) | 8.2.8 | 3.9+ | Pełnoekranowy interfejs terminalowy |
| [rich](https://pypi.org/project/rich/) | 15.0.0 | 3.9+ | Formatowanie, Markdown i kolory w terminalu |
| [typer](https://pypi.org/project/typer/) | 0.29.3 | 3.11+ | Polecenia CLI i podpowiedzi |

**Co daje deepagents „z pudełka”** ([dokumentacja](https://docs.langchain.com/oss/python/deepagents/customization), [harness](https://docs.langchain.com/oss/python/deepagents/harness/index.html)):

- Funkcja `create_deep_agent(model, tools, system_prompt, subagents, skills, memory, permissions, backend, interrupt_on, checkpointer, store, …)`.
- Wbudowane narzędzia: `ls`, `read_file`, `write_file`, `edit_file`, `glob`, `grep`, `execute` (tylko z backendem, który uruchamia komendy) i `task` (podagenci).
- Listy zadań `write_todos` deepagents 0.7.44 domyślnie nie daje: toolkit dodaje ją sam przez `TodoListMiddleware` z LangChain (`core/factory.py`).
- Backendy plików: w stanie rozmowy (domyślny), na dysku, z uruchamianiem komend lokalnie, w magazynie LangGraph oraz złożony (routing po ścieżce).
- Skille jako katalogi z SKILL.md ładowane stopniowo, pamięć projektu z AGENTS.md, uprawnienia do ścieżek, zatwierdzanie wywołań (`interrupt_on`), obsługa MCP, automatyczne streszczanie długiego kontekstu.

**Ważne dla decyzji:** LangChain ma własne [Deep Agents CLI](https://www.langchain.com/blog/introducing-deepagents-cli). Pakiet `deepagents-cli` 0.3.0 na PyPI jest dziś cienkim klientem (zależy od `langgraph-sdk`), a pełny CLI instaluje się skryptem. Nasz toolkit nie powinien go dublować: jego wartość to tworzenie i uruchamianie *własnych* narzędzi, po polsku, z instalacją jednym wheelem.

**Haczyk do pilnowania:** `deepagents` 0.7.44 ciągnie obowiązkowo `langchain-anthropic` i `langchain-google-genai`, nawet gdy używamy innego dostawcy. To kilka MB zbędnych paczek, ale nie blokuje instalacji.

## 5. Architektura i zależności

Większość pracy robią deepagents i LangGraph; nasz kod to interfejs, rejestr narzędzi, fabryka agentów i warstwa uprawnień. Dzięki temu zmiany w deepagents dotykają jednego modułu, a nie całego programu.

**Architektura: 4 warstwy** — nasz kod to cienka warstwa między terminalem a deepagents.

```
Ty w terminalu
      │
      ▼
┌─ Interfejs ───────────────────────────────────────────────────────────┐
│ Czat TUI (Textual, podgląd kroków)                                    │
│ Tryb wsadowy (diy run, wynik tekst lub JSON)                          │
│ Polecenia CLI (init, new, doctor, tools)                              │
└───────────────────────────────────────────────────────────────────────┘
      │
      ▼
┌─ Rdzeń toolkitu (nasz kod) ───────────────────────────────────────────┐
│ Konfiguracja: profile i modele, klucze z .env                         │
│ Rejestr narzędzi: tools/, skills/, serwery MCP                        │
│ Fabryka agentów: pliki agentów TOML, create_deep_agent                │
│ Uprawnienia: zatwierdzanie, dziennik wywołań                          │
└───────────────────────────────────────────────────────────────────────┘
      │
      ▼
┌─ Silnik (gotowe biblioteki) ──────────────────────────────────────────┐
│ deepagents: planowanie, pliki, podagenci, skille, pamięć              │
│ LangGraph + LangChain: graf, checkpointy SQLite, przerwania, MCP      │
└───────────────────────────────────────────────────────────────────────┘
      │
      ▼
┌─ Zasoby zewnętrzne ───────────────────────────────────────────────────┐
│ Dostawca modelu: chmura albo lokalny                                  │
│ Workspace: pliki projektu, AGENTS.md                                  │
│ Serwery MCP: osobne procesy lub HTTP                                  │
└───────────────────────────────────────────────────────────────────────┘
```

Rdzeń nie zależy od interfejsu: TUI i tryb wsadowy korzystają z tej samej fabryki agentów.

**Układ pakietu (proponowany)**

```
diy_agent_toolkit/
  cli/        polecenia Typer: init, new, run, doctor, tools
  tui/        aplikacja Textual: czat, panel kroków, okna zatwierdzeń
  core/
    config.py     profile, modele, klucze (TOML + .env)
    registry.py   wykrywanie narzędzi, skilli, serwerów MCP
    factory.py    składanie agenta przez create_deep_agent
    permissions.py  uprawnienia, lista dozwolonych komend, dziennik
    providers.py  adaptery dostawców modeli
  templates/  szablony dla diy new (narzędzie, skill, agent)
  builtin/    wbudowane agenty, w tym agent-konstruktor
```

**Pliki użytkownika**

| Miejsce | Zawartość |
| --- | --- |
| `~/.diy/config.toml` | Profile, domyślny model, serwery MCP dostępne wszędzie |
| `~/.diy/tools/`, `~/.diy/skills/` | Narzędzia i skille globalne |
| `~/.diy/threads.sqlite` | Zapisane rozmowy (checkpointer LangGraph) |
| `<projekt>/.diy/` | Narzędzia, skille, agenci i konfiguracja tylko tego projektu |
| `<projekt>/AGENTS.md` | Pamięć i zasady projektu |

**Zależności**

| Pakiet | Rodzaj | Uwagi |
| --- | --- | --- |
| deepagents `>=0.7,<0.8` | obowiązkowa | Ciągnie langchain, langgraph, langchain-anthropic, langchain-google-genai |
| langgraph-checkpoint-sqlite | obowiązkowa | Zapis rozmów w SQLite; wheele sprawdzone na 3 platformach |
| textual, rich, typer, prompt-toolkit | obowiązkowa | Interfejs |
| python-dotenv, tomli-w | obowiązkowa | Konfiguracja (odczyt TOML jest w Pythonie od 3.11) |
| langchain-openai | obowiązkowa | Pierwszy dostawca: OpenAI oraz serwery zgodne z jego API (LM Studio, vLLM, Ollama) |
| langchain-anthropic | obowiązkowa | Drugi dostawca (etap 4): modele Claude. Instaluje go już deepagents, więc nie zwiększa instalacji |
| langchain-mistralai | extra `[mistral]` | Drugi dostawca (etap 4): Mistral AI. Gotowe wheele, ok. 8 MB (tokenizers, huggingface_hub) |
| langchain-ollama | extra `[ollama]` | Modele lokalne |
| langchain-mcp-adapters, mcp | extra `[mcp]` | Klient serwerów MCP oraz serwer `diy mcp` (stdio i streamable HTTP przez uvicorn/starlette) |
| cryptography | extra `[mcp]` | Certyfikat HTTPS dla `diy mcp --http`; gotowe wheele abi3 na 3 systemy |
| pypdfium2, pdfplumber | extra `[pdf]` | Narzędzie `read_pdf` (F-18, etap 5): pypdfium2 (Apache/BSD, ok. 4 MB) szybko czyta tekst i wykrywa strony z liniami, pdfplumber (MIT, ciągnie pdfminer.six, Pillow i cryptography; razem z pypdfium2 ok. 20 MB pobierania) zamienia tabele z ramkami na Markdown. Gotowe wheele na 3 systemy. PyMuPDF odrzucony: licencja AGPL i ok. 65 MB |
| keyring | extra `[keyring]` (wydanie 1.1) | Klucze w systemowym magazynie haseł (F-35). Czysty Python; na Windows pywin32-ctypes, w Linuksie SecretStorage z jeepney i cryptography (gotowe wheele) |
| pytest, ruff, mypy, build | tylko dla deweloperów | Nie trafiają do użytkownika |

## 6. Plan działania: etapy i kamienie milowe

Najpierw sprawdzamy największe ryzyko, czyli instalację jednym wheelem na trzech systemach, potem budujemy od rdzenia do interfejsu. Każdy etap kończy się działającą wersją, którą można zainstalować i wypróbować.

**Wersja 1.0 w około 14 tygodni, w sześciu etapach**

| Etap | Czas | Zakres prac | Kamień milowy |
| --- | --- | --- | --- |
| Etap 0 · Fundament | ok. 1 tydzień | Repozytorium, pyproject, CI z testem wheeli na 3 systemach, szkielet polecenia diy | M0: instalacja z pliku .whl działa na Windows, macOS i Linux |
| Etap 1 · Rdzeń agenta | ok. 2 tygodnie | Konfiguracja i profile, adapter dostawcy, fabryka agentów na create_deep_agent, diy run | M1: diy run wykonuje zadanie i używa narzędzi plikowych w workspace |
| Etap 2 · Interfejs terminalowy | ok. 2–3 tygodnie | Czat w Textual, strumieniowanie, panel kroków i zadań, zatwierdzanie z diffem, polecenia / | M2: pełna rozmowa z agentem w TUI, zapis i wznawianie wątków |
| Etap 3 · Własne narzędzia, automatyzacje i serwer MCP | ok. 4 tygodnie | Rejestr tools/ i skills/, MCP, agenci TOML, diy new, przepływy YAML z logiem, serwer diy mcp (stdio oraz HTTPS z tokenem) | M3: własne narzędzie w 10 minut; przepływ działa z crona i jako narzędzie w kliencie MCP |
| Etap 4 · Agent-konstruktor i bezpieczeństwo | ok. 2 tygodnie | Agent piszący narzędzia z opisu, uprawnienia, lista dozwolonych komend, dziennik, drugi dostawca | M4: agent tworzy i testuje działające narzędzie na podstawie opisu słownego |
| Etap 5 · Wydanie 1.0 | ok. 2–3 tygodnie | Dokumentacja PL i EN, samouczek, diy doctor, narzędzie read_pdf (dodatek [pdf]), testy na modelu lokalnym, publikacja wheela | M5: wydanie 1.0 spełnia wszystkie wymagania z priorytetem Musi |

Czasy są orientacyjne i zależą od tego, ile czasu tygodniowo masz na projekt. Etap nie startuje, dopóki poprzedni kamień milowy nie przejdzie na wszystkich trzech systemach.

Stan z 17 grudnia 2026: etapy 0–5 zakończone, wydanie 1.0.0 (11 grudnia 2026), 1.1.0 (12 grudnia 2026), 1.2.0 (16 grudnia 2026) i 1.3.0 (17 grudnia 2026); lista zmian w [CHANGELOG.md](../CHANGELOG.md).

**Wydanie 1.1** (zakres ustalony 11 grudnia 2026, wymagania w [wymagania.md](wymagania.md#wydanie-11)): cały zakres zrobiony, wydane 12 grudnia 2026 jako 1.1.0.

| Zakres | Wymagania |
| --- | --- |
| Kalkulator kosztów: tokeny wejścia, wyjścia i z cache oraz koszt dla każdego profilu, ceny w konfiguracji, reset liczników w wybranym momencie (`/cost`, `diy cost`), **zrobione** | F-09 |
| Klucze w systemowym magazynie haseł (dodatek `[keyring]`, polecenie `diy keys`), **zrobione** | F-35 |
| Interfejs po angielsku z wyborem języka (`DIY_LANG`, `[ui] lang`, język systemu), **zrobione** | F-36 |
| Zagnieżdżeni podagenci (A → A1 → A1a) przez `CompiledSubAgent`: wykrywanie cykli, limit głębokości, zatwierdzanie na każdym poziomie, drzewo podagentów w TUI, **zrobione** | F-19 |
| Podagent stosuje `read_only` i `approve` ze swojego pliku zamiast dziedziczyć uprawnienia głównego agenta, **zrobione** | F-23 |
| Izolacja skilli: pole `skills` ogranicza odczyt plików skilli (`read_file`, `glob`, `grep`, podkatalogi, `/.diy/skills/`, trasy innych agentów), a nie tylko listę; ścieżki sprawdzane po rozwiązaniu, bez wielkości liter na Windows, **zrobione** | F-43 |
| Testy scenariuszy na modelu lokalnym: atrapa Ollamy w testach automatycznych (CI bez modelu i bez GPU), testy z prawdziwą Ollamą (`pytest -m local`), instrukcja Ollamy w Dockerze na CPU i lista modeli do prób, naprawa zepsutego JSON-u argumentów narzędzi, **zrobione** | ryzyko „model lokalny słabo wywołuje narzędzia” |

**Wydanie 1.2** (zakres otwarty 14 grudnia 2026, wymagania w [wymagania.md](wymagania.md#wydanie-12)): cały zakres zrobiony, wydane 16 grudnia 2026 jako 1.2.0.

| Zakres | Wymagania |
| --- | --- |
| Wyłączenie weryfikacji certyfikatu HTTPS w profilu (`verify_ssl = false`) dla serwera z certyfikatem self-signed, z ostrzeżeniami, **zrobione** | F-37 |
| Skille zgodne ze standardem Agent Skills (agentskills.io): walidacja nazwy i pól, pola opcjonalne, ostrzeżenia w `diy tools list` i `diy doctor`, `diy skills check`, **zrobione** | F-24 |
| `diy skills add`: import skilli z GitHuba (zip przez HTTPS, bez gita), archiwum `.zip`, katalogu lub repozytorium git, z podglądem i pytaniem o zaufanie, **zrobione** | F-25 |
| Uruchamianie skryptów skilli narzędziem `run_skill_script` za zgodą (w czacie „zawsze dla tego skilla”, bez człowieka lista `[skills] allow`), bez kluczy API, z limitem czasu, **zrobione** | F-26 |
| Zależności skryptów skilli: wykrywanie braków (`requirements.txt` i importy), `diy skills deps` instaluje gotowe wheele do `~/.diy/skill-deps/<skill>`, ostrzeżenia w `diy skills add` i `diy doctor`, **zrobione** | F-27 |
| `allowed-tools` ze `SKILL.md` zawęża narzędzia agenta, gdy pracuje ze skillem, **zrobione** | F-28 |

**Wydanie 1.3** (zakres otwarty 17 grudnia 2026, wymagania w [wymagania.md](wymagania.md#wydanie-13)): wydane 17 grudnia 2026 jako 1.3.0; poprawki w kolejnych 1.3.x.

| Zakres | Wymagania |
| --- | --- |
| Pluginy w układzie Claude Code (skille, agenci, `.mcp.json`) z narzędziami `tools/`, przepływami `flows/` i zależnościami: `diy plugins add/list/remove/update/deps`, `--link` do pracy na żywo, **zrobione** | F-29 |

Kandydaci do dalszych wersji: eksport agenta jako własnego wheela (F-22), wbudowany harmonogram (bez crona), wyzwalacze przepływów (np. nowy plik w katalogu) i galeria przykładowych narzędzi i automatyzacji.

## 7. Założenia, ryzyka i otwarte pytania

**Założenia przyjęte w tym dokumencie** (do potwierdzenia)

- Minimalny Python 3.11, bo tego wymagają deepagents i langchain 1.x.
- Interfejs pełnoekranowy na Textual; prostszy tryb liniowy na prompt_toolkit + Rich jako zapas.
- Konfiguracja w TOML, rozmowy w SQLite przez checkpointer LangGraph.
- Robocza nazwa pakietu `diy-agent-toolkit`, polecenie `diy`.
- Odbiorca: osoba umiejąca napisać prostą funkcję w Pythonie, pracująca sama na swoim komputerze.
- Decyzja z 4 grudnia 2026: pierwszy dostawca to OpenAI i serwery zgodne z jego API (LM Studio, vLLM, Ollama w trybie zgodności). Jedna integracja daje chmurę i model lokalny; kolejny dostawca dopiero w etapie 4.
- Decyzja z 7 grudnia 2026: w etapie 4 dochodzą dwaj dostawcy: Anthropic (w instalacji podstawowej) i Mistral AI (dodatek `[mistral]`).
- Decyzja z 9 grudnia 2026: lokalne czytanie PDF (F-18, narzędzie `read_pdf`) wchodzi do 1.0 w etapie 5 jako dodatek `[pdf]`.
- Decyzje z 11 grudnia 2026: licencja MIT; systemowy magazyn haseł, kalkulator kosztów i angielski interfejs przechodzą do wydania 1.1; wydanie 1.0.0 publikowane jako pliki w GitHub Releases (PyPI później).
- Decyzja z 11 grudnia 2026: zagnieżdżeni podagenci (F-19) i uprawnienia z pliku podagenta (F-23) wchodzą do wydania 1.1. Ryzyka: cykle w definicjach, koszty (każdy poziom ma własny kontekst, a deepagents dodaje na każdym poziomie podagenta general-purpose), przekazywanie zgód przez kilka poziomów grafów.
- Decyzja z 11 grudnia 2026: izolacja skilli (F-43) wchodzi do wydania 1.1, razem z F-19 i F-23, bo zmienia ten sam kod tras i uprawnień. Test na 1.0.0 pokazał, że pole `skills` filtruje tylko `ls` katalogu głównego skilli. Przy włączonej powłoce albo `[access]` obejmującym `~/.diy` pole `skills` nadal nie jest izolacją; mówi o tym dokumentacja.
- 12 grudnia 2026: F-19, F-23 i F-43 zrobione razem na gałęzi `etap-11-podagenci-skille`. Każdy poziom podagentów to osobny graf deepagents (`CompiledSubAgent`) z własnym backendem plików, więc widzi tylko trasy swoich skilli; strażnik ścieżek skilli działa też w katalogach z `[access]`, więc wyjątkiem pozostaje tylko powłoka (i własne narzędzia). Nowa sekcja `[agents]` (`max_depth`, `max_steps`).

**Ryzyka**

| Ryzyko | Skutek | Jak ograniczamy |
| --- | --- | --- |
| deepagents (0.7.x) zmienia API między wersjami | Psują się nasze adaptery | Cienka warstwa adaptera, przypięty zakres wersji, test zgodności w CI co tydzień z najnowszą wersją |
| Nowa zależność bez wheela na którejś platformie | Instalacja wymaga kompilatora | Kontrola `--only-binary` w CI dla każdej platformy przed wydaniem |
| Model lokalny słabo wywołuje narzędzia | Agent nie działa na Ollamie | Lista modeli do prób w README, testy scenariuszy na modelu lokalnym (od 1.1), zepsuty JSON argumentów wraca do modelu jako błąd, `OLLAMA_CONTEXT_LENGTH` w instrukcji Dockera |
| PDF z tabelami bez ramek, nagłówkiem tabeli powtórzonym na kolejnej stronie lub zagnieżdżonymi komórkami | `read_pdf` oddaje tabelę jako zwykły tekst albo w kawałkach | Wtedy tekst strony w kolejności czytania; model multimodalny może czytać PDF bezpośrednio; testy na prawdziwych dokumentach (taryfy banku wypadły dobrze) |
| Textual źle działa w starym terminalu Windows | Nieczytelny interfejs | Tryb uproszczony `--plain` |
| Własne narzędzia to dowolny kod | Szkoda na komputerze użytkownika | Zatwierdzanie, ostrzeżenia, dziennik wywołań; brak automatycznego pobierania narzędzi z sieci |
| Pokrywanie się z oficjalnym Deep Agents CLI | Projekt traci sens | Skupienie na tworzeniu narzędzi, scaffoldzie i agencie-konstruktorze |

**Otwarte pytania do Ciebie**

- [x] Który drugi dostawca w etapie 4? Rozstrzygnięte 7 grudnia 2026: Anthropic i Mistral AI.
- [ ] Czy praca w pełni offline (tylko model lokalny) jest wymaganiem 1.0, czy dodatkiem?
- [x] Główny system: Windows (testy ręczne każdego etapu).
- [x] PyPI czy wheel do pobrania? Rozstrzygnięte 11 grudnia 2026: 1.0.0 w GitHub Releases, PyPI później.
- [x] Repozytorium na GitHubie: założone w etapie 0.
- [ ] Ostateczna nazwa pakietu i polecenia.
- [x] Język interfejsu: w 1.0 polski, angielski w 1.1 (F-36); dokumentacja w obu językach od 1.0.

## Źródła

- [Deep Agents: customization](https://docs.langchain.com/oss/python/deepagents/customization)
- [Deep Agents: harness](https://docs.langchain.com/oss/python/deepagents/harness/index.html)
- [Introducing Deep Agents CLI](https://www.langchain.com/blog/introducing-deepagents-cli)
- Wersje i zależności: PyPI JSON API dla [deepagents](https://pypi.org/project/deepagents/), [deepagents-cli](https://pypi.org/project/deepagents-cli/), [langgraph](https://pypi.org/project/langgraph/), [langchain](https://pypi.org/project/langchain/), [textual](https://pypi.org/project/textual/), sprawdzone 4 grudnia 2026.
