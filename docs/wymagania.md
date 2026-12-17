# DIY Agent Toolkit: wymagania systemu

> Źródło: dokument referencyjny „DIY Agent Toolkit: plan działania i wymagania systemu” (https://claude.ai/artifact/7tqLRsg77gCdszYu12tFtq), stan z 9 grudnia 2026.

Cel, architektura i plan etapów: zob. [plan.md](plan.md).

## 3. Wymagania funkcjonalne

Priorytety: **Musi** = warunek wydania 1.0, **Powinien** = 1.0 jeśli starczy czasu, **Może** = później, **1.1** = zaplanowane na wydanie 1.1 (zob. [Wydanie 1.1](#wydanie-11)). Nazwa polecenia `diy` jest robocza.

| ID | Wymaganie | Priorytet |
| --- | --- | --- |
| **Interfejs terminalowy** |  |  |
| F-01 | `diy` bez argumentów otwiera interaktywny czat z agentem w bieżącym katalogu (workspace). | Musi |
| F-02 | Odpowiedzi strumieniowane na żywo, z renderowaniem Markdown i kolorowaniem kodu. | Musi |
| F-03 | Widoczne kroki agenta: lista zadań (`write_todos`), wywołania narzędzi z argumentami i skróconym wynikiem. | Musi |
| F-04 | Zatwierdzanie operacji ryzykownych (zapis pliku, komenda powłoki, własne narzędzia oznaczone jako ryzykowne): tak / nie / zawsze w tej sesji, z podglądem diffu. | Musi |
| F-05 | Polecenia z ukośnikiem: `/help`, `/model`, `/tools`, `/agents`, `/new`, `/resume`, `/copy`, `/clear`, `/exit`. Kopiowanie zaznaczenia i odpowiedzi do schowka. | Musi |
| F-06 | Historia wpisanych poleceń, wieloliniowe wejście, przerwanie odpowiedzi klawiszem Esc lub Ctrl+C. | Musi |
| F-07 | Wskazywanie plików przez `@ścieżka` z podpowiedziami. | Powinien |
| F-08 | Licznik tokenów i kosztu sesji (gdy dostawca podaje użycie). | Powinien |
| **Tworzenie narzędzi i agentów** |  |  |
| F-10 | Własne narzędzie jako funkcja Pythona z dekoratorem `@tool` w katalogu `tools/` projektu lub użytkownika, wykrywane automatycznie. | Musi |
| F-11 | Obsługa skilli: katalogi z SKILL.md w `skills/`, przekazywane do deepagents. | Musi |
| F-12 | Podłączanie serwerów MCP z pliku konfiguracyjnego (stdio i HTTP). | Musi |
| F-13 | Definicja agenta w pliku TOML/YAML: nazwa, opis, prompt, model, narzędzia, skille, podagenci, uprawnienia. | Musi |
| F-14 | `diy new tool <nazwa>`, `diy new skill <nazwa>`, `diy new agent <nazwa>` tworzą gotowy do edycji szkielet z przykładem i testem. | Musi |
| F-15 | Tryb „zbuduj mi narzędzie”: wbudowany agent-konstruktor pisze narzędzie lub skill na podstawie opisu słownego, uruchamia jego test i rejestruje je. | Powinien |
| F-16 | `diy tools test <nazwa>` uruchamia narzędzie z podanymi argumentami bez modelu (szybkie sprawdzenie). | Powinien |
| F-17 | Pamięć projektu w AGENTS.md wczytywana do każdej rozmowy. | Musi |
| F-18 | Wbudowane narzędzie `read_pdf` (dodatek `[pdf]`) czyta PDF lokalnie i zwraca Markdown: tekst stron w kolejności czytania (pypdfium2), tabele z ramkami jako tabele Markdown (pdfplumber), z wyborem zakresu stron. To zapas dla słabszych modeli i modeli bez obsługi PDF: przy takim modelu `@plik.pdf` kieruje do `read_pdf` zamiast `read_file`. Strona bez warstwy tekstu (skan) daje komunikat zamiast treści. | Powinien |
| **Uruchamianie** |  |  |
| F-20 | Tryb wsadowy: `diy run <agent> "zadanie"` wykonuje zadanie bez TUI i wypisuje wynik (tekst lub JSON). | Musi |
| F-21 | Zapis i wznawianie rozmów (wątków) między uruchomieniami. | Musi |
| F-22 | Eksport agenta jako samodzielnego skryptu lub własnego wheela. | Może |
| **Konfiguracja i modele** |  |  |
| F-30 | Wybór dostawcy i modelu w profilu, zmiana w trakcie sesji poleceniem `/model`. Dostawcy w 1.0: OpenAI i serwery zgodne z jego API, Anthropic, Mistral AI. | Musi |
| F-31 | Klucze API z plików `.env` i zmiennych środowiskowych (systemowy magazyn haseł: F-35 w wydaniu 1.1). | Musi |
| F-32 | `diy init` przeprowadza pierwszą konfigurację (dostawca, klucz, test połączenia). | Musi |
| F-33 | `diy doctor` sprawdza wersję Pythona, zależności, klucze i połączenie z modelem. | Powinien |
| F-34 | Praca za proxy firmowym: adres proxy i lista adresów bez proxy (NO_PROXY) w sekcji `[network]` konfiguracji, login i hasło do proxy w `.env` (nigdy w TOML, maskowane w komunikatach), certyfikaty z systemowego magazynu lub z pliku CA (proxy z inspekcją HTTPS). Zmienne `HTTPS_PROXY`/`NO_PROXY` działają, gdy konfiguracja nie podaje proxy. `diy init` pyta o te ustawienia. | Musi |
| **Bezpieczeństwo** |  |  |
| F-40 | Agent widzi tylko workspace; dostęp poza nim wymaga jawnej zgody (mechanizm `permissions` deepagents). Zgoda to sekcja `[access]` w pliku użytkownika albo `--add-dir` / `--add-dir-write`; katalogi widoczne jako `/zewn/<nazwa>/`, domyślnie tylko do odczytu. | Musi |
| F-41 | Komendy powłoki wyłączone domyślnie; włączane w konfiguracji użytkownika (`[shell]`) lub opcją `--shell`, każda wymaga zatwierdzenia, chyba że jest na liście dozwolonych (komendy sklejane i z przekierowaniem zawsze pytają). Bez człowieka (`diy run`, przepływy) działają tylko komendy z listy albo zatwierdzone w pliku przepływu (`approve: [shell]`). Komendy nie dostają kluczy API ani haseł. | Musi |
| F-42 | Dziennik wszystkich wywołań narzędzi w pliku lokalnym (`~/.diy/logs/tools-RRRR-MM.jsonl`, bez sekretów), także odrzuconych; podgląd `diy tools log`. | Powinien |

**Automatyzacje (pliki przepływów)**

Automatyzacja to plik opisujący przepływ, który silnik `diy` wykonuje bez trybu interaktywnego. Łączy kroki stałe (pobierz, przefiltruj, zapisz) z krokami agenta korzystającego z narzędzi użytkownika; pod spodem każdy przepływ działa jako graf LangGraph.

| ID | Wymaganie | Priorytet |
| --- | --- | --- |
| F-50 | Przepływ zapisany w pliku YAML: lista kroków z nazwą, typem, wejściem i wyjściem; wynik kroku dostępny dla kolejnych przez odwołanie (np. `${{ kroki.pobierz.wynik }}`). | Musi |
| F-51 | Typy kroków: `tool` (wywołanie narzędzia bez modelu), `agent` (zadanie dla agenta z wybranymi narzędziami i skillami), `python` (wywołanie funkcji użytkownika). | Musi |
| F-52 | Przepływ w Pythonie dla złożonej logiki: funkcja z dekoratorem `@flow`, w której kroki to zwykłe wywołania, a toolkit buduje z niej graf LangGraph. | Powinien |
| F-53 | Sterowanie przepływem w YAML: warunek `when`, pętla `for_each` po liście, ponowienie kroku (`retry`) i krok wykonywany przy błędzie (`on_error`). | Powinien |
| F-54 | Uruchamianie `diy run plik.yaml --input klucz=wartość` lub `--input-file dane.json`; parametry wejściowe zadeklarowane w pliku, z typami i wartościami domyślnymi. | Musi |
| F-55 | Praca bez człowieka: kod wyjścia 0 przy sukcesie i różny od 0 przy błędzie, brak pytań w terminalu. Kroki wymagające zatwierdzenia albo dostają zgodę w pliku przepływu, albo przerywają przebieg z czytelnym komunikatem. | Musi |
| F-56 | Gotowe do crona i Harmonogramu zadań Windows: `diy flow schedule plik.yaml` wypisuje gotowy wpis crontab lub polecenie `schtasks` z pełnymi ścieżkami. | Powinien |
| F-57 | Log każdego przebiegu w `~/.diy/runs/<data>-<przepływ>/`: wejście, wynik i czas każdego kroku, wywołania narzędzi, końcowy wynik w JSON. `diy flow runs` pokazuje historię. | Musi |
| F-58 | `diy flow validate plik.yaml` sprawdza składnię, istnienie narzędzi i parametry bez uruchamiania; `diy new flow <nazwa>` tworzy szkielet z przykładem. | Musi |
| F-59 | Agent-konstruktor (F-15) potrafi też napisać plik przepływu na podstawie opisu słownego. | Może |

**Serwer MCP (gotowe zadania dla innych aplikacji)**

Toolkit wystawia swoje przepływy i narzędzia jako lokalny serwer MCP, więc można je wywoływać z Claude Desktop, VS Code, Cursora i innych klientów MCP.

| ID | Wymaganie | Priorytet |
| --- | --- | --- |
| F-60 | `diy mcp` uruchamia serwer MCP na transporcie stdio: bez portu sieciowego i bez własnych kluczy, uruchamiany przez klienta jako proces lokalny. | Musi |
| F-61 | Każdy przepływ i narzędzie z rejestru jest wystawiane jako narzędzie MCP; opcja w pliku przepływu lub konfiguracji pozwala coś ukryć. | Musi |
| F-62 | Schemat argumentów narzędzia MCP powstaje automatycznie z parametrów wejściowych przepływu (F-54) lub sygnatury funkcji narzędzia. | Musi |
| F-63 | Zadania są bezstanowe: przyjmują wejście, zwracają wynik; każde wywołanie zapisuje log przebiegu jak w F-57. | Musi |
| F-64 | Zatwierdzanie wywołań odbywa się po stronie klienta MCP; dopytanie użytkownika w trakcie zadania przez MCP elicitation. | Musi |
| F-65 | Postęp długich zadań przekazywany przez powiadomienia o postępie MCP. | Powinien |
| F-66 | `diy mcp config <klient>` wypisuje gotowy fragment konfiguracji dla Claude Desktop, VS Code i Cursora. | Powinien |
| F-67 | `diy mcp --http` uruchamia serwer także na transporcie streamable HTTP: tylko po HTTPS i z tokenem (`Authorization: Bearer`), domyślnie nasłuch na `127.0.0.1`. Certyfikat tworzy toolkit (lokalne CA + certyfikat serwera, bez zewnętrznych programów) albo użytkownik podaje własny certyfikat i klucz (np. firmowy). Token trzymany w `~/.diy/.env`, nie w plikach TOML. | Musi |

## 4. Wymagania niefunkcjonalne i ograniczenia instalacyjne

Najważniejsze ograniczenie: użytkownik z samym Pythonem 3.11+ instaluje toolkit poleceniem `pip install diy-agent-toolkit` (lub `pipx` / `uv tool install`) i nic poza tym nie musi instalować ani kompilować.

**Instalacja i dystrybucja**

| ID | Wymaganie |
| --- | --- |
| N-01 | Nasz pakiet to czysty wheel `py3-none-any`: tylko kod Pythona i pliki danych, bez rozszerzeń w C. |
| N-02 | Każda zależność obowiązkowa musi mieć gotowe wheele na Windows x64, macOS (arm64 i x64) i Linux x64 dla Pythona 3.11 do 3.14. CI sprawdza to przez `pip download --only-binary=:all:` dla każdej platformy. |
| N-03 | Zero zewnętrznych programów: brak wymogu Node.js, Dockera, Gita, kompilatora ani bazy danych. Dane trzymane w SQLite (wbudowany w Pythona) i plikach. |
| N-04 | Zależności opcjonalne jako extras: `[mcp``]`, `[mistral``]`, `[pdf``]`, `[all]` (od 1.1 także `[keyring``]`). Modele lokalne (Ollama, LM Studio) działają przez API zgodne z OpenAI, bez osobnego dodatku. Integracje z OpenAI (langchain-openai) i Anthropic (langchain-anthropic, instalowany i tak przez deepagents) są w instalacji podstawowej; Mistral AI (langchain-mistralai) jest dodatkiem `[mistral]`. |
| N-05 | Wersje zależności przypięte zakresem (np. `deepagents>=0.7,<0.8`), bo deepagents jest przed 1.0 i zmienia API. |
| N-06 | Możliwa instalacja offline: `pip download` tworzy katalog wheeli, `pip install --no-index --find-links` instaluje bez sieci. |
| N-07 | Pobranie instalacji podstawowej do 60 MB (w 1.0: ok. 25 MB wheeli, po rozpakowaniu ok. 150 MB). |

**Jakość i wydajność**

| ID | Wymaganie |
| --- | --- |
| N-10 | Start `diy` do czatu gotowego do pisania w mniej niż 2 s na typowym laptopie (leniwe importy LangChain). |
| N-11 | Pierwszy token odpowiedzi widoczny tak szybko, jak poda go dostawca; TUI nie blokuje się podczas pracy agenta. |
| N-12 | Działa w Windows Terminal, PowerShell, cmd, macOS Terminal, iTerm2 i typowych terminalach Linuksa, także przez SSH. Tryb uproszczony (bez pełnego ekranu) dla terminali bez obsługi. |
| N-13 | Pokrycie testami rdzenia co najmniej 80%, testy bez sieci dzięki atrapie modelu. |
| N-14 | Typowanie statyczne (mypy lub pyright) i lint (ruff) w CI. |

**Bezpieczeństwo i prywatność**

| ID | Wymaganie |
| --- | --- |
| N-20 | Klucze API nigdy nie trafiają do logów, historii rozmów ani plików projektu. |
| N-21 | Brak telemetrii domyślnie. LangSmith wyłączony, chyba że użytkownik go włączy. |
| N-22 | Przy modelu lokalnym żadne dane nie opuszczają komputera. |
| N-23 | Narzędzia z `tools/` to kod uruchamiany z pełnymi prawami użytkownika; dokumentacja i ostrzeżenie przy pierwszym wczytaniu obcego katalogu. |
| N-24 | Serwer MCP po HTTP nie przyjmuje żądań bez poprawnego tokenu ani połączeń bez TLS; ustawienia sieci (adres, port, certyfikat) pochodzą tylko z konfiguracji użytkownika, nie z plików projektu. |

**Użyteczność i utrzymanie**

| ID | Wymaganie |
| --- | --- |
| N-30 | Dokumentacja po polsku i angielsku (1.0). Interfejs w 1.0 po polsku; angielski interfejs z wyborem języka z ustawień systemu w wydaniu 1.1 (F-36). |
| N-31 | Od instalacji do pierwszego własnego narzędzia w mniej niż 10 minut według samouczka. |
| N-32 | Czytelne komunikaty błędów z sugestią naprawy, bez surowych stack trace'ów (pełny ślad w trybie `--debug`). |
| N-33 | Licencja MIT (decyzja z 11 grudnia 2026), wersjonowanie semantyczne, lista zmian w CHANGELOG.md. |

## Wydanie 1.1

Zakres ustalony 11 grudnia 2026, po zamknięciu zakresu 1.0.

| ID | Wymaganie | Priorytet |
| --- | --- | --- |
| F-09 | Kalkulator kosztów: polecenie `/cost` w czacie i `diy cost` pokazują sumę tokenów wejściowych, wyjściowych i z cache oraz koszt, osobno dla każdego profilu i modelu. Liczniki zapisywane w `~/.diy/threads.sqlite` (wątek, profil, model, dzień, tokeny wejścia/wyjścia/cache), także z `diy run`, przepływów i serwera MCP. Ceny w konfiguracji (`[prices."<model>"]`, USD za 1 mln tokenów: `input`, `output`, `cache_read`, `cache_write`), bez wbudowanej tabeli cen. Gdy serwer nie podaje użycia (część serwerów lokalnych), wynik to „brak danych”, a nie zero. Reset liczników w wybranym momencie (`/cost reset`, `diy cost reset [--profile P]`): koszt liczony od ostatniego resetu, historia zostaje. | 1.1 |
| F-35 | Klucze API i hasło do proxy w systemowym magazynie haseł (Menedżer poświadczeń Windows, Pęk kluczy macOS, Secret Service w Linuksie) przez dodatek `[keyring]`. `diy init` pyta, gdzie zapisać klucz; kolejność odczytu: zmienna środowiskowa, `.env`, magazyn haseł. `diy doctor` pokazuje źródło klucza. Cron i Harmonogram zadań działają dalej z `.env`, gdy magazyn jest niedostępny. Zarządzanie: `diy keys` (lista ze źródłem, `set`, `move --to keyring|env`, `delete`); w `~/.diy/keyring.json` tylko nazwy kluczy; `DIY_KEYRING=0` wyłącza odczyt. **Zrobione** (gałąź `etap-11-keyring`). | 1.1 |
| F-36 | Interfejs po angielsku: komunikaty CLI i TUI w dwóch językach, wybór automatyczny z ustawień systemu, z możliwością zmiany (`DIY_LANG`, `[ui] lang`). Teksty w kodzie po polsku w `tr()`, tłumaczenia w `locales/en.py` (test pilnuje kompletności), szablony `diy new` po angielsku w `templates/en/`. **Zrobione** (gałąź `etap-11-angielski`). | 1.1 |
| F-19 | Zagnieżdżeni podagenci: podagent z pliku TOML może mieć własne `subagents` (np. A → A1 → A1a). Każdy poziom to pełny agent podłączony jako `CompiledSubAgent` deepagents, z tym samym workspace, uprawnieniami i dziennikiem. Cykle w definicjach (np. A → B → A) to błąd konfiguracji ze wskazaniem ścieżki; limit głębokości w konfiguracji (`[agents] max_depth`, domyślnie 3) i limit kroków na poziom. Zatwierdzanie narzędzi w czacie działa na każdym poziomie. TUI pokazuje kroki podagentów z wcięciem według poziomu, a `/agents` i `diy tools` pokazują drzewo podagentów. Limit kroków: `[agents] max_steps` (domyślnie 100). `diy doctor` pokazuje cykle, zbyt głębokie drzewa i liczbę poziomów. W 1.0 pole `subagents` podagenta było pomijane. **Zrobione** (gałąź `etap-11-podagenci-skille`). | 1.1 |
| F-43 | Izolacja skilli: agent i podagent z polem `skills` mogą czytać tylko pliki swoich skilli, a nie tylko widzieć je na liście. Ograniczenie obejmuje wszystkie operacje odczytu (`ls` w podkatalogach, `read_file`, `glob`, `grep`), skille projektu w workspace (`/.diy/skills/`) oraz trasy skilli innych agentów i podagentów. Ścieżki są sprawdzane po rozwiązaniu (`..`, symlinki prowadzące poza katalog skilla) i bez rozróżniania wielkości liter na Windows. Ograniczenie działa też w `read_pdf` i w katalogach z `[access]` (np. gdy `[access]` obejmuje `~/.diy`). W 1.0 pole `skills` filtrowało tylko listę skilli w katalogu głównym. Dokumentacja mówi wprost, że to nie jest izolacja, gdy włączona jest powłoka (`[shell]`), i że własne narzędzia działają z uprawnieniami użytkownika. **Zrobione** (gałąź `etap-11-podagenci-skille`). | 1.1 |
| F-23 | Uprawnienia podagenta z jego pliku: `read_only` i `approve` z definicji podagenta są stosowane do jego narzędzi (w 1.0 podagent dziedziczył uprawnienia głównego agenta). Podagent nie może mieć szerszych uprawnień niż agent, który go wywołuje: `read_only` i zgody (`approve`, narzędzia ryzykowne) agenta wywołującego obowiązują też podagentów. **Zrobione** (gałąź `etap-11-podagenci-skille`). | 1.1 |

## Wydanie 1.2

Zakres otwarty 14 grudnia 2026.

| ID | Wymaganie | Priorytet |
| --- | --- | --- |
| F-37 | Wyłączenie weryfikacji certyfikatu HTTPS serwera modelu polem profilu `verify_ssl = false` (np. firmowy LiteLLM z certyfikatem self-signed za proxy). Tylko dla tego profilu (decyzja z 14 grudnia 2026: profil, nie cała sekcja `[network]`), u wszystkich dostawców i razem z proxy z `[network]`. Ostrzeżenie przy starcie i w `diy doctor`. Dozwolone tylko w konfiguracji użytkownika (`~/.diy/config.toml`); plik projektu może tylko włączyć weryfikację. **Zrobione** (gałąź `etap-12-weryfikacja-tls`). | 1.2 |
| F-24 | Zgodność skilli ze standardem Agent Skills (agentskills.io): nazwa 1-64 znaki (małe litery, także spoza ASCII, cyfry i myślniki; bez `--` i myślnika na początku lub końcu; równa nazwie katalogu), `description` do 1024 znaków, opcjonalne `license`, `compatibility` (do 500 znaków), `metadata` (tekst → tekst) i `allowed-tools` (zawęża narzędzia, F-28). Skille niezgodne ze standardem działają dalej (łagodne przejście dla skilli z 1.0/1.1), ale `diy tools list` i `diy doctor` je oznaczają; `diy skills check` pokazuje szczegóły. `diy new skill` i agent-konstruktor tworzą skille zgodne ze standardem. **Zrobione** (gałąź `etap-12-skille`). | 1.2 |
| F-25 | `diy skills add <źródło>`: instalacja skilli z repozytorium GitHub (archiwum zip przez HTTPS z ustawieniami `[network]`, bez programu git), archiwum `.zip` (plik lub adres), katalogu lokalnego albo innego repozytorium git (wymaga programu git). Walidacja według F-24, podgląd (zgodność, licencja, pliki, skrypty) i pytanie o zaufanie przed instalacją; wybór skilli (`--skill`, `--all`), cel `.diy/skills/` projektu albo `~/.diy/skills/` (`-g`). Bezpieczne rozpakowanie (bez `..`, ścieżek bezwzględnych i dowiązań, limit rozmiaru). Toolkit nie uruchamia skryptów skilli przy instalacji (uruchamia je agent, F-26). **Zrobione** (gałąź `etap-12-skille`). | 1.2 |
| F-26 | Skrypty skilli: narzędzie `run_skill_script(skill, script, arguments, timeout)` uruchamia plik z katalogu skilla agenta (Python toolkitu dla `.py`; `.sh`, `.js`, `.ps1` i inne przez program z PATH) bez powłoki, w katalogu roboczym, bez kluczy API, tokenów i haseł w środowisku, z limitem czasu `[skills] timeout`. Ścieżki spoza katalogu skilla są odrzucane; ścieżki workspace w argumentach (`/dane/x.pdf`) są zamieniane na ścieżki na dysku. W czacie każde uruchomienie czeka na zgodę („zawsze” = ten skill do końca sesji); bez człowieka działają tylko skille z `[skills] allow`, w przepływie zgodę daje `approve: [run_skill_script]`. Sekcja `[skills]` (`scripts`, `allow`, `timeout`) tylko w `~/.diy/config.toml`; projekt może jedynie wyłączyć skrypty. Narzędzie pojawia się tylko u agenta, którego skille mają skrypty. **Zrobione** (gałąź `etap-12-skrypty-skilli`). | 1.2 |
| F-27 | Zależności skryptów skilli: wykrywanie braków z `requirements.txt` skilla i z importów w plikach `.py` (analiza `ast`, bez uruchamiania; pomija bibliotekę standardową, moduły skilla i importy w `try/except ImportError`). `diy skills deps [skill] [--check] [--package] [--yes] [--json]` instaluje brakujące pakiety przez `pip install --target ~/.diy/skill-deps/<skill> --only-binary :all:` (albo `uv pip`, gdy brak pip) z proxy i certyfikatami z `[network]`. Katalog trafia do `PYTHONPATH` tylko skryptów tego skilla i komend powłoki agenta z tym skillem (agent ma w prompcie zakaz `pip install`); środowisko toolkitu zostaje nietknięte, a usunięcie katalogu usuwa zależności. Zapis wersji Pythona: po jej zmianie `diy doctor` każe zainstalować ponownie. Braki pokazują `diy skills add` i `diy doctor`. **Zrobione** (gałąź `etap-12-skrypty-skilli`). | 1.2 |
| F-28 | `allowed-tools` ze `SKILL.md` zawęża narzędzia: gdy agent w bieżącym zadaniu (od ostatniej wiadomości użytkownika) przeczyta `SKILL.md` skilla z tą listą, może użyć tylko narzędzi z listy, narzędzi do czytania plików, `write_todos` i `run_skill_script`; wywołanie innego narzędzia dostaje odmowę (w czacie bez pytania o zgodę). Lista narzędzi wysyłana do modelu się nie zmienia, bo Anthropic wiąże bloki thinking z listą narzędzi. Nazwy z Claude Code (`Read`, `Write`, `Edit`, `Bash(...)`, `Glob`, `Grep`, `Task`, `mcp__serwer__narzędzie`) są tłumaczone na narzędzia toolkitu. Skill bez `allowed-tools` niczego nie zawęża. **Zrobione** (gałąź `etap-12-skrypty-skilli`). | 1.2 |

## Wydanie 1.3

Zakres otwarty 17 grudnia 2026.

| ID | Wymaganie | Priorytet |
| --- | --- | --- |
| F-29 | Pluginy w układzie Claude Code z rozszerzeniami toolkitu: `diy plugins add <źródło>` (GitHub przez zip, git, `.zip`, katalog; `--plugin`/`--all` dla repozytorium z `.claude-plugin/marketplace.json`; `--link` podpina katalog bez kopiowania do pracy na żywo; `-g` = `~/.diy/plugins/`, domyślnie `.diy/plugins/` projektu), `list`, `remove`, `update`, `deps`. Plugin dostarcza skille (`skills/`, izolacja F-43), agentów (`agents/*.md` Claude Code z pominięciem jego nazw narzędzi i `agents/*.toml`), serwery MCP (`.mcp.json` ze zmiennymi `${CLAUDE_PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_DATA}`, `${DIY_PYTHON}`, `${user_config.x}` → zmienna środowiskowa) oraz, jako rozszerzenia toolkitu, narzędzia `tools/*.py` (osobny pakiet Pythona na plugin, katalog na końcu `sys.path`), przepływy `flows/` i zależności `requirements.txt` (do `~/.diy/plugin-deps/<plugin>`, gotowe wheele). Komendy, hooki, serwery LSP i `bin/` są pomijane z ostrzeżeniem. Kod pluginów projektu działa tylko w zaufanym katalogu (N-23); błąd pluginu nie zatrzymuje toolkitu (ostrzeżenia w `diy tools list` i `diy doctor`). | 1.3 |
