# DIY Agent Toolkit

> Wersja 1.0. Działa na Windows, macOS i Linux z Pythonem 3.11–3.14. **[English version](README.en.md)**

DIY Agent Toolkit to zestaw narzędziowy w Pythonie do szybkiego tworzenia **własnych narzędzi opartych o agentów LLM** na własnym komputerze. Bazuje na [LangChain](https://docs.langchain.com/), [LangGraph](https://www.langchain.com/langgraph) i [deepagents](https://pypi.org/project/deepagents/), a pracuje się z nim w terminalu, w stylu Claude Code.

## Główne funkcje

- **CLI w stylu Claude Code**: interaktywny czat w terminalu (Textual) ze strumieniowaniem odpowiedzi, podglądem kroków agenta, zatwierdzaniem ryzykownych operacji z podglądem diffu i poleceniami `/help`, `/model`, `/resume` itd.
- **Własne narzędzia**: funkcja Pythona z dekoratorem `@tool` w katalogu `.diy/tools/`, skill (katalog z `SKILL.md`) albo zewnętrzny serwer MCP. Szkielety tworzy `diy new`, a agent-konstruktor potrafi napisać narzędzie z opisu słownego.
- **Pluginy**: `diy plugins add` instaluje pluginy w układzie Claude Code (skille, agenci, serwery MCP) z narzędziami Pythona i przepływami, z repozytorium, archiwum albo katalogu (`--link` do pracy na żywo).
- **Własni agenci**: definicja agenta (prompt, model, narzędzia, podagenci, uprawnienia) w pliku TOML, bez pisania kodu.
- **Automatyzacje w plikach przepływów**: przepływ w YAML (lub w Pythonie z `@flow`) łączący kroki stałe z krokami agenta, uruchamiany bez TUI, także z crona lub Harmonogramu zadań Windows, z logiem każdego przebiegu.
- **Serwer MCP**: `diy mcp` wystawia przepływy i narzędzia jako narzędzia MCP dla Claude Desktop, VS Code, Cursora i innych klientów.
- **Instalacja z wheela**: czysty wheel `py3-none-any`; wystarczy Python 3.11+, bez kompilacji, Node.js, Dockera i innych programów.
- **Modele**: OpenAI oraz serwery zgodne z jego API (LM Studio, vLLM, Ollama), więc działa z chmurą i z modelem lokalnym, a także Anthropic (Claude) i Mistral AI.

## Szybki start

```bash
pip install diy_agent_toolkit-1.3.0-py3-none-any.whl   # plik z GitHub Releases
diy init                           # dostawca, model, klucz API, test połączenia
diy doctor                         # sprawdzenie instalacji
cd moj-projekt && diy              # czat z agentem w tym katalogu
```

Pierwsze własne narzędzie, agent, przepływ i serwer MCP krok po kroku: **[samouczek](docs/samouczek.md)** (ok. 20 minut). Gotowy wynik samouczka jest w [examples/kursy-walut](examples/kursy-walut/).

## Jak używać

### 1. Instalacja

Pobierz plik `diy_agent_toolkit-1.3.0-py3-none-any.whl` z zakładki **Releases** repozytorium na GitHubie i zainstaluj go (najlepiej w środowisku wirtualnym):

```bash
pip install diy_agent_toolkit-1.3.0-py3-none-any.whl
# dodatki opcjonalne: MCP, dostawca Mistral AI, czytanie PDF albo wszystko naraz:
pip install "diy_agent_toolkit-1.3.0-py3-none-any.whl[mcp,mistral,pdf]"
pip install "diy_agent_toolkit-1.3.0-py3-none-any.whl[all]"
```

Dodatek do zainstalowanego już toolkitu: `pip install "diy-agent-toolkit[pdf]"` (pip doinstaluje tylko brakujące paczki z PyPI).

Można też użyć `pipx install <plik.whl>` lub `uv tool install <plik.whl>`. Po publikacji na PyPI wystarczy `pip install diy-agent-toolkit`.

Instalacja bez internetu (np. na komputerze w odciętej sieci): na komputerze z siecią pobierz wszystkie wheele dla docelowego systemu i Pythona, przenieś katalog i zainstaluj z niego:

```bash
pip download -d wheele --only-binary=:all: --platform win_amd64 --python-version 3.13 "diy_agent_toolkit-1.3.0-py3-none-any.whl[all]"
pip install --no-index --find-links wheele "diy_agent_toolkit-1.3.0-py3-none-any.whl[all]"
```

### 2. Konfiguracja

```bash
diy init
```

Kreator pyta o dostawcę (OpenAI, Anthropic, Mistral AI, Ollama, LM Studio albo inny serwer zgodny z API OpenAI), model i klucz API, a na koniec testuje połączenie. Bez pytań:

```bash
diy init -y --provider openai --api-key sk-...        # klucz trafi do ~/.diy/.env
diy init -y --provider anthropic --api-key sk-ant-... # Claude, domyślnie claude-sonnet-5-5
diy init -y --provider mistral --api-key ...          # wymaga dodatku [mistral]
diy init -y --provider ollama --model qwen3           # Ollama na http://localhost:11434/v1
diy init -y --provider lmstudio --model nazwa-modelu  # LM Studio na http://localhost:1234/v1
diy init -y --provider compatible --profile vllm --base-url http://serwer:8000/v1 --model m
```

Profile są w `~/.diy/config.toml` (katalog można zmienić zmienną `DIY_HOME`), a projekt może je nadpisać w `<projekt>/.diy/config.toml`:

```toml
default_profile = "openai"

[profiles.openai]
provider = "openai"
model = "gpt-6.2-sol"
api_key_env = "OPENAI_API_KEY"

[profiles.claude]
provider = "anthropic"
model = "claude-sonnet-5-5"
api_key_env = "ANTHROPIC_API_KEY"

[profiles.mistral]
provider = "mistral"                 # pip install "diy-agent-toolkit[mistral]"
model = "mistral-medium-latest"
api_key_env = "MISTRAL_API_KEY"

[profiles.ollama]
provider = "openai-compatible"
base_url = "http://localhost:11434/v1"
model = "qwen3"
# opcjonalnie: temperature, timeout (s), max_retries,
# pdf = "auto" | "model" | "text"   (jak model czyta PDF-y, zob. niżej)
# stream_usage = false              (serwer bez stream_options, zob. model lokalny)
# verify_ssl = false                (bez weryfikacji certyfikatu HTTPS, zob. sieć i proxy)
```

Dostawcy (`provider`): `openai`, `openai-compatible` (wymaga `base_url`), `anthropic` i `mistral`. U Anthropica i Mistrala `base_url` jest opcjonalny (np. bramka firmowa przed API). Gdy profil nie podaje `api_key_env`, klucz jest brany ze zmiennej `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` albo `MISTRAL_API_KEY`. Ustawienia proxy z sekcji `[network]` i pole `verify_ssl` działają u wszystkich dostawców. W trakcie czatu `/model claude` przełącza na inny profil, także innego dostawcy.

Klucze nie są zapisywane w `config.toml`. Profil wskazuje tylko nazwę zmiennej (`api_key_env`), a jej wartość pochodzi ze zmiennej środowiskowej albo z pliku `.env` w katalogu projektu lub w `~/.diy/` (zmienne ustawione w systemie mają pierwszeństwo):

```bash
# .env w katalogu projektu
OPENAI_API_KEY=sk-...
```

Profile `openai`, `anthropic`, `mistral`, `ollama` i `lmstudio` są wbudowane, więc działają także bez pliku konfiguracji.

#### Klucze w systemowym magazynie haseł (dodatek `[keyring]`)

Zamiast w pliku `.env` klucze API i login z hasłem do proxy mogą leżeć w magazynie haseł systemu: Menedżerze poświadczeń Windows, Pęku kluczy macOS albo Secret Service w Linuksie (GNOME Keyring, KWallet). Wystarczy dodatek `pip install "diy-agent-toolkit[keyring]"` (czysty Python, bez kompilacji). Wtedy `diy init` pyta, gdzie zapisać klucz (`--store keyring|env` bez pytania; z `--yes` bez `--store` zostaje `.env`, jak w 1.0).

Kolejność odczytu: zmienna środowiskowa, `.env` w katalogu projektu, `~/.diy/.env`, magazyn haseł. Klucze są wpisami usługi `diy-agent-toolkit`, a w `~/.diy/keyring.json` toolkit trzyma tylko ich nazwy (bez wartości). Zarządzanie:

```bash
diy keys                                      # lista: skąd pochodzi klucz i kto go używa (bez wartości)
diy keys set OPENAI_API_KEY                   # zapis (wartość wpisujesz bez echa); --store env do pliku
diy keys move ANTHROPIC_API_KEY --to keyring  # z ~/.diy/.env do magazynu (i --to env z powrotem)
diy keys delete MISTRAL_API_KEY               # usuń z magazynu i z ~/.diy/.env
```

Zadania z crona i Harmonogramu zadań często nie mają dostępu do magazynu (np. zadanie Windows „uruchamiaj bez względu na to, czy użytkownik jest zalogowany”, Linux bez sesji D-Bus). Klucze dla takich zadań trzymaj w `~/.diy/.env` (`diy keys move NAZWA --to env`); komunikat o brakującym kluczu i `diy doctor` mówią, gdy klucz jest w magazynie, ale nie dało się go odczytać. `DIY_KEYRING=0` wyłącza odczyt z magazynu.

#### Język interfejsu

Interfejs (pomoc, komunikaty, czat, `diy doctor`, szablony `diy new`) jest po polsku albo po angielsku. Domyślnie toolkit bierze język systemu: polski system daje polski interfejs, każdy inny angielski. Zmiana na stałe w `~/.diy/config.toml`:

```toml
[ui]
lang = "pl"   # albo "en", "auto" (język systemu)
```

albo na jedno uruchomienie zmienną `DIY_LANG` (ma pierwszeństwo), np. `DIY_LANG=en diy doctor`, w PowerShellu `$env:DIY_LANG="en"`. Agent odpowiada w języku, w którym napiszesz zadanie.

#### Sprawdzenie instalacji: `diy doctor`

Gdy coś nie działa, zacznij od `diy doctor`. Sprawdza wersję Pythona, zależności i dodatki (`[mcp]`, `[mistral]`, `[pdf]`, `[keyring]`), pliki konfiguracji, magazyn haseł, klucz API profilu (pokazuje tylko początek i koniec oraz to, skąd pochodzi: zmienna, plik `.env` albo magazyn haseł), proxy i certyfikaty, katalog `~/.diy`, własne narzędzia projektu, a na końcu wysyła do modelu krótkie zapytanie testowe. Przy każdym problemie podaje, co zrobić.

```bash
diy doctor                 # profil domyślny, z testem połączenia
diy doctor -p claude       # wybrany profil (można podać kilka razy)
diy doctor --all           # wszystkie profile z konfiguracji
diy doctor --offline       # bez sieci: bez testu modelu i serwerów MCP
diy doctor --json          # wynik dla skryptów; kod wyjścia 1, gdy są błędy
```

#### Koszt i zużycie tokenów: `/cost` i `diy cost`

Każde wywołanie modelu (czat, `diy run`, przepływy, serwer MCP, podagenci, `diy new --opis`) zapisuje tokeny wejścia, wyjścia i z cache w `~/.diy/threads.sqlite`, osobno dla każdego profilu i modelu. Ceny podajesz sam w `config.toml` (USD za 1 mln tokenów; toolkit nie ma wbudowanej tabeli cen, bo te się zmieniają). Nazwa w cudzysłowie musi być dokładnie taka jak pole `model` w profilu (`/model` ją pokazuje). `cache_read` i `cache_write` są opcjonalne, bez nich tokeny z cache liczą się po cenie `input`:

```toml
[prices."gpt-4.1"]
input = 2.0
output = 8.0
cache_read = 0.5

[prices."claude-sonnet-4-5"]
input = 3.0
output = 15.0
cache_read = 0.3
cache_write = 3.75
```

```bash
diy cost                   # od ostatniego resetu, każdy profil i model
diy cost --all             # cała historia
diy cost -p openai --json  # jeden profil, wynik dla skryptów
diy cost reset             # licz od zera (wszystkie profile); historia zostaje
diy cost reset -p openai   # tylko jeden profil
```

W czacie `/cost` pokazuje to samo oraz zużycie bieżącej rozmowy, `/cost reset [profil]` zeruje liczniki, a `/cost all` pokazuje całą historię. Gdy serwer nie podaje zużycia (część serwerów lokalnych), wynik to „brak danych”, a nie zero.

### Praca za proxy firmowym

`diy init` pyta, czy łączysz się przez proxy, albo przyjmuje opcje:

```bash
diy init --proxy http://proxy.firma.pl:8080 --no-proxy ".firma.pl,intranet" \
         --proxy-user jan --system-certs
```

Ustawienia trafiają do sekcji `[network]` w `~/.diy/config.toml`:

```toml
[network]
proxy = "http://proxy.firma.pl:8080"
no_proxy = ".firma.pl,intranet"     # localhost i 127.0.0.1 są zawsze bez proxy
system_certs = true                 # CA firmy z magazynu systemu (Windows, macOS, Linux)
# ca_bundle = "C:/certs/firma.pem"  # albo plik PEM z certyfikatem CA
```

##### Serwer z certyfikatem self-signed (`verify_ssl = false`)

Gdy serwer modelu w firmie (np. LiteLLM) ma certyfikat self-signed albo wystawiony przez CA, którego nie ma w systemie, najpierw spróbuj `system_certs = true` albo `ca_bundle` z plikiem PEM tego certyfikatu (lub CA firmy). Jeśli to nie działa, wyłącz weryfikację certyfikatu tylko w profilu tego serwera:

```toml
[profiles.litellm]
provider = "openai-compatible"
base_url = "https://litellm.firma.pl/v1"
model = "gpt-4o"
api_key_env = "LITELLM_API_KEY"
verify_ssl = false                  # NIEBEZPIECZNE: bez sprawdzania certyfikatu serwera
```

Działa u wszystkich dostawców (`openai`, `openai-compatible`, `anthropic`, `mistral`) i razem z proxy z sekcji `[network]`. Pozostałe profile dalej sprawdzają certyfikaty, tak samo narzędzia (`http_client()`), serwery MCP i przepływy. Bez weryfikacji każdy na drodze do serwera (w sieci lub na proxy) może podsłuchać klucz API i treść rozmowy, dlatego `diy` ostrzega przy starcie (`diy run`, przepływy, serwer MCP na stderr, czat na ekranie startowym i po `/model`), a `diy doctor` pokazuje ostrzeżenie przy profilu. `verify_ssl = false` wolno ustawić tylko w `~/.diy/config.toml`; plik projektu (`.diy/config.toml`) może tylko włączyć weryfikację z powrotem.

Login i hasło do proxy są tylko w `~/.diy/.env` albo w magazynie haseł (`DIY_PROXY_USER`, `DIY_PROXY_PASSWORD`; zob. [dodatek `[keyring]`](#klucze-w-systemowym-magazynie-haseł-dodatek-keyring)), nigdy w `config.toml`, i nie pojawiają się w komunikatach. Bez sekcji `[network]` działają standardowe zmienne `HTTPS_PROXY`, `HTTP_PROXY` i `NO_PROXY` (także z pliku `.env`). Obsługiwane jest logowanie Basic; proxy wymagające NTLM lub Kerberosa bez hasła nie są obsługiwane.

#### Model lokalny w Dockerze (Ollama na CPU)

Model lokalny nie wymaga karty graficznej: mały model (1,5–3 mld parametrów) działa na zwykłym procesorze, wolniej niż w chmurze, ale wystarczająco do prób i prostych zadań. Dane nie opuszczają komputera i nie potrzeba klucza API. Najprościej uruchomić Ollamę z oficjalnego obrazu Dockera:

```bash
docker run -d --name ollama -p 11434:11434 -v ollama:/root/.ollama \
       -e OLLAMA_CONTEXT_LENGTH=16384 ollama/ollama
docker exec ollama ollama pull qwen2.5:1.5b     # ok. 1 GB, jednorazowo
```

`OLLAMA_CONTEXT_LENGTH` jest ważne: bez karty graficznej Ollama domyślnie daje modelowi okno 4096 tokenów, a sam opis narzędzi agenta ma ich ok. 5–6 tys. Przy za małym oknie Ollama po cichu ucina początek rozmowy i model „zapomina” narzędzia. Wolumen `ollama` przechowuje pobrane modele po usunięciu kontenera. Potem:

```bash
diy init -y --provider ollama --model qwen2.5:1.5b   # profil ollama, test połączenia
diy doctor -p ollama                                 # albo samo sprawdzenie
diy chat -p ollama -m qwen2.5:1.5b                   # bez zmiany profilu
```

Wbudowany profil `ollama` wskazuje `http://localhost:11434/v1` i nie używa klucza. Połączenia z `localhost` i `127.0.0.1` zawsze omijają proxy firmowe. Na wolnym procesorze pierwsza odpowiedź trwa dłużej (wczytanie modelu, przetworzenie opisu narzędzi), więc warto wydłużyć czas oczekiwania w profilu:

```toml
[profiles.ollama]
model = "qwen2.5:1.5b"
timeout = 600          # sekundy; domyślnie 120
temperature = 0        # mniej przypadkowe wywołania narzędzi
```

| Model | Pobranie | Uwagi na CPU |
| --- | --- | --- |
| `qwen2.5:1.5b` | ok. 1 GB | Najszybszy; proste zadania i pojedyncze narzędzia |
| `qwen2.5:3b`, `llama3.2:3b` | ok. 2 GB | Pewniejsze wywołania narzędzi, około dwa razy wolniej |
| `qwen3` (domyślny w profilu `ollama`) | ok. 5 GB | Bez GPU wolny; na komputer z kartą graficzną |

Zatrzymanie i ponowne uruchomienie: `docker stop ollama`, `docker start ollama`. Gdy serwer nie działa albo model nie jest pobrany, `diy` mówi to wprost i podaje polecenie, które to naprawia. Licznik tokenów i `diy cost` działają także z Ollamą (koszt zostaje pusty, bo model lokalny nie ma ceny w `[prices]`). Serwer, który odrzuca pole `stream_options`, obsłuży profil z `stream_usage = false`. Małe modele czasem wysyłają zepsute argumenty narzędzi; agent odsyła wtedy modelowi błąd i prosi o poprawkę (najwyżej 3 razy w jednym zadaniu).

### 3. Czat z agentem

```bash
cd moj-projekt
diy
```

Otwiera interaktywny czat w bieżącym katalogu (workspace). Agent widzi tylko ten katalog, a zapis, zmiana i usuwanie plików wymagają Twojej zgody.

- Odpowiedź pojawia się na żywo, z Markdownem i kolorowaniem kodu. Kroki agenta (wywołania narzędzi i skrócone wyniki) widać w rozmowie, a lista zadań agenta w panelu po prawej.
- Przy zapisie lub zmianie pliku pojawia się okno z diffem: **t** (tak), **n** (nie), **z** (zawsze dla tego narzędzia do końca sesji).
- **Enter** wysyła, **Shift+Enter**, **Ctrl+J** albo `\` na końcu linii dodaje nową linię, **↑/↓** przewija historię wpisów, **Esc** lub **Ctrl+C** przerywa odpowiedź, **Ctrl+D** kończy.
- `@ścieżka` dołącza plik do wiadomości, np. `Popraw literówki w @docs/plan.md`. Po wpisaniu `@` pojawiają się podpowiedzi plików (↑/↓, Tab lub Enter wstawia). `@katalog/` dołącza listę plików, a ścieżkę ze spacją ujmij w cudzysłów: `@"moje notatki.md"`. Dołączane są pliki tekstowe z katalogu roboczego (do 100 KB na plik, 300 KB razem), nigdy `.env`. Obrazy (png, jpg, gif, webp) i PDF-y nie są wklejane: agent dostaje ich ścieżkę i odczytuje je narzędziem `read_file` (model musi obsługiwać obrazy), a PDF przy modelu bez obsługi PDF-ów narzędziem `read_pdf` (zob. niżej). Działa też w `--plain` i w `diy run`.
- Polecenia: `/help`, `/model [profil lub model]`, `/tools`, `/agents`, `/cost [reset|all]`, `/new`, `/resume [nr lub id]`, `/copy [all|kod]`, `/clear`, `/exit`.
- Kopiowanie: zaznacz tekst myszą i naciśnij Ctrl+C; Ctrl+O (lub `/copy`) kopiuje ostatnią odpowiedź, `/copy all` całą rozmowę, `/copy kod` ostatni blok kodu. Na Windows tekst trafia do schowka systemowego bez dodatkowych programów. Zaznaczenie przez sam terminal: Shift + przeciąganie myszą.
- Rozmowy zapisują się w `~/.diy/threads.sqlite`, osobno dla każdego katalogu.

```bash
diy -c                       # wznów ostatnią rozmowę w tym katalogu
diy chat --resume 3f2a       # wznów rozmowę po id (wystarczy początek)
diy chat -p ollama -m qwen3  # inny profil lub model
diy chat --read-only         # agent tylko czyta pliki
diy chat --plain             # tryb liniowy: stare terminale, SSH, przekierowane wejście
diy threads                  # lista rozmów (--all: ze wszystkich katalogów, --delete ID)
```

#### Czytanie PDF bez pomocy modelu (dodatek `[pdf]`)

Modele OpenAI i Anthropic czytają PDF-y same. Modele lokalne (`openai-compatible`) i Mistral zwykle nie, dlatego toolkit ma narzędzie `read_pdf`, które czyta PDF na Twoim komputerze i oddaje modelowi Markdown:

```bash
pip install "diy-agent-toolkit[pdf]"      # pypdfium2 + pdfplumber, gotowe wheele, ok. 20 MB
```

- tekst stron w kolejności czytania, tabele z ramkami jako tabele Markdown (scalone komórki nagłówka są łączone, np. `Cena netto`, `Cena brutto`),
- tabela, która przechodzi na kolejną stronę bez powtórzonego nagłówka, dostaje nagłówek z poprzedniej strony (z dopiskiem „ciąg dalszy tabeli ze strony N”),
- zakres stron: agent może poprosić o `pages="1-3"`, `"2,5"` albo `"10-"`; długi wynik (ponad 40 tys. znaków) jest obcinany na granicy strony z informacją, które strony doczytać,
- strona bez warstwy tekstu (skan) daje komunikat zamiast treści; rozpoznawania tekstu z obrazów (OCR) nie ma.

Jak profil czyta PDF-y, ustawia pole `pdf`: `auto` (domyślnie: `model` dla `openai` i `anthropic`, `text` dla pozostałych), `model` (plik trafia do modelu przez `read_file`) albo `text` (agent używa `read_pdf`, a `@plik.pdf` kieruje do `read_pdf`). Gdy dodatek jest zainstalowany, `read_pdf` jest dostępne zawsze, także dla mocnych modeli (przydaje się przy długich dokumentach i tabelach z liczbami).

Gdy wejście nie jest terminalem (np. `echo "pytanie" | diy`), czat sam przechodzi w tryb liniowy, a prośby o zapis odrzuca, bo nie ma kogo zapytać. Do pracy bez człowieka służy `diy run`.

### 4. Własne narzędzia, skille i agenci

Pierwsze własne narzędzie w kilka minut:

```bash
diy new tool kurs_walut       # .diy/tools/kurs_walut.py z przykładem i test_kurs_walut.py
diy tools test kurs_walut     # uruchamia testy narzędzia, bez modelu i bez klucza API
diy tools test kurs_walut --arg tekst="Ala ma kota"   # wywołanie z argumentami
diy                           # agent widzi nowe narzędzie od razu
```

Narzędzie to zwykła funkcja Pythona z dekoratorem `@tool`. Model wybiera je po nazwie, opisie (docstring) i opisach parametrów:

```python
from typing import Annotated
from diy_agent_toolkit import tool


@tool
def kurs_walut(waluta: Annotated[str, "Kod waluty, np. EUR"]) -> float:
    """Zwraca średni kurs waluty w złotych."""
    ...


@tool(risky=True)  # w czacie każde wywołanie czeka na Twoją zgodę
def wyslij_mail(do: str, tresc: str) -> str:
    """Wysyła e-mail."""
    ...
```

Do zapytań HTTP w narzędziach używaj `http_client()`: to klient httpx z ustawieniami proxy i certyfikatów z sekcji `[network]` (F-34), więc narzędzie działa też w sieci firmowej:

```python
from diy_agent_toolkit import http_client, tool


@tool
def kurs_walut(waluta: Annotated[str, "Kod waluty, np. EUR"]) -> float:
    """Zwraca średni kurs waluty w złotych (API NBP)."""
    with http_client() as client:
        r = client.get(f"https://api.nbp.pl/api/exchangerates/rates/a/{waluta}/?format=json")
        r.raise_for_status()
        return r.json()["rates"][0]["mid"]
```

**Agent-konstruktor** (F-15) pisze narzędzie albo skill na podstawie opisu słownego:

```bash
diy new tool kurs_walut --opis "Pobiera średni kurs waluty z API NBP dla kodu, np. EUR"
diy new skill notatka-ze-spotkania --opis "Zamienia notatki ze spotkania w listę decyzji i zadań"
```

Dla narzędzia model pisze kod i testy, a toolkit uruchamia testy w osobnym procesie (limit 90 s, bez kluczy API w środowisku). Gdy coś nie przechodzi, błędy wracają do modelu, który poprawia pliki (do 4 prób). Zapisuje tylko narzędzie, którego testy przeszły; przed uruchomieniem kodu pyta o zgodę (`--yes` pomija pytanie, np. w skryptach). Dla skilla sprawdza nagłówek SKILL.md. Model wybierasz przez `-p profil`. Kod napisany przez model przejrzyj przed użyciem.

Zwykłe `from langchain_core.tools import tool` też działa. Każdy plik `*.py` w katalogu narzędzi jest wczytywany; pomijane są pliki zaczynające się od `_` (moduły pomocnicze, które narzędzia mogą importować) i od `test_`.

Gdzie leżą pliki (projekt ma pierwszeństwo przed użytkownikiem):

| Rodzaj | W projekcie | Dla wszystkich projektów (`-g`) |
| --- | --- | --- |
| Narzędzia | `.diy/tools/*.py` | `~/.diy/tools/` |
| Skille | `.diy/skills/<nazwa>/SKILL.md` | `~/.diy/skills/` |
| Agenci | `.diy/agents/<nazwa>.toml` | `~/.diy/agents/` |
| Serwery MCP | `.diy/config.toml` | `~/.diy/config.toml` |

```bash
diy new skill raport-tygodniowy   # SKILL.md z instrukcjami, które agent czyta, gdy pasują do zadania
diy new agent analityk            # plik TOML: opis, prompt, narzędzia, skille, podagenci, model
diy run analityk "Podsumuj pliki CSV w katalogu dane/"
diy chat --agent analityk         # albo: diy -a analityk
diy tools list                    # wszystko, co widzi toolkit, z ostrzeżeniami o błędach
```

Plik agenta (wszystkie pola opcjonalne):

```toml
description = "Analizuje dane sprzedażowe"
prompt = "Odpowiadaj tabelą. Kwoty podawaj w złotych."
tools = ["kurs_walut", "fetch__*"]   # brak pola = wszystkie narzędzia, [] = żadne
skills = ["raport-tygodniowy"]       # brak pola = wszystkie skille; z polem agent czyta tylko te
subagents = ["badacz"]               # inni agenci, którym ten agent zleca podzadania
profile = "ollama"                   # albo model = "..."
read_only = true
approve = ["kurs_walut"]             # dodatkowe narzędzia wymagające zgody w czacie
```

**Podagenci** to zwykli agenci z własnych plików, więc mogą mieć swoich podagentów (np. `analityk → badacz → czytelnik`). Każdy poziom ma własne narzędzia, skille, model, `read_only` i `approve` ze swojego pliku, ale nigdy szersze uprawnienia niż agent, który go wywołuje: `read_only` i zgody agenta wywołującego obowiązują też jego podagentów. W czacie zgoda jest potrzebna na każdym poziomie, a kroki podagentów są pokazane z wcięciem. `/agents` i `diy tools list` pokazują drzewo podagentów. Cykl (`a → b → a`) i zbyt głębokie zagnieżdżenie to błąd konfiguracji ze wskazaniem ścieżki; `diy doctor` je pokazuje. Limity ustawia się w `config.toml`:

```toml
[agents]
max_depth = 3       # poziomy podagentów pod agentem głównym (domyślnie 3)
max_steps = 100     # limit kroków jednego podagenta w jednym zadaniu (domyślnie 100)
```

Każdy poziom ma własny kontekst, więc głębokie drzewa zużywają więcej tokenów.

**Skille ze standardu Agent Skills.** Skill to katalog z plikiem `SKILL.md` zgodny ze specyfikacją [agentskills.io](https://agentskills.io/specification), tą samą co w Claude Code i deepagents. Nagłówek ma pola `name` (małe litery, cyfry i myślniki, do 64 znaków, bez `--` i myślnika na początku lub końcu, taka sama jak nazwa katalogu) i `description` (do 1024 znaków), a opcjonalnie `license`, `compatibility` (do 500 znaków), `metadata` (słownik tekst → tekst) i `allowed-tools`. Pole `allowed-tools` zawęża narzędzia agenta, gdy pracuje ze skillem (niżej). Skill, który łamie standard (np. ma `_` w nazwie albo pola spoza specyfikacji), działa dalej, ale `diy tools list` oznacza go `!`, a `diy doctor` pokazuje ostrzeżenie. Szczegóły i podpowiedź poprawnej nazwy daje `diy skills check`.

Gotowe skille instaluje `diy skills add` z repozytorium GitHub, archiwum `.zip` (plik albo adres) albo katalogu, np. z [anthropics/skills](https://github.com/anthropics/skills) (licencja Apache 2.0):

```bash
diy skills add https://github.com/anthropics/skills --skill pdf --skill xlsx   # wybrane skille z repozytorium
diy skills add https://github.com/anthropics/skills/tree/main/skills/docx -g   # jeden skill do ~/.diy/skills/
diy skills add moje-skille.zip --all          # wszystkie skille z archiwum
diy skills add ../inny-projekt/.diy/skills/raport --force   # z katalogu, nadpisuje istniejący
diy skills check                              # zgodność skilli projektu i użytkownika ze standardem
```

Repozytorium GitHub toolkit pobiera jako archiwum zip przez HTTPS (z proxy i certyfikatami z `[network]`), bez programu git; `--ref` wybiera gałąź lub tag, `--path` podkatalog. Inne repozytoria git (adres z końcówką `.git`) wymagają programu git. Przed instalacją toolkit pokazuje każdy skill: zgodność ze standardem, licencję, liczbę plików i skrypty, i pyta o potwierdzenie (`--yes` pomija pytanie). Skille z błędami (np. bez nagłówka) są pomijane, a `--strict` pomija też te, które łamią standard. Domyślnie skille trafiają do `.diy/skills/` projektu, z `-g` do `~/.diy/skills/`; obok `SKILL.md` toolkit zapisuje `.diy-source.json` (źródło i data instalacji). Skill to instrukcje, które agent wykonuje, a jego skrypty agent uruchamia za Twoją zgodą (niżej), więc instaluj skille tylko ze źródeł, którym ufasz. Po instalacji toolkit sprawdza, czy skryptom niczego nie brakuje.

**Skrypty skilli.** Gdy skill ma skrypty (np. `scripts/fill_form.py` w skillu `pdf`), agent uruchamia je narzędziem `run_skill_script`: bez powłoki, w katalogu roboczym, bez kluczy API, tokenów i haseł w środowisku i z limitem czasu. Pliki `.py` działają na Pythonie toolkitu, a `.sh`, `.js`, `.ps1` i inne przez program z PATH (`bash`, `node`, `powershell`). W czacie każde uruchomienie czeka na zgodę: t / n / z, gdzie z oznacza wszystkie skrypty tego skilla do końca sesji. Bez człowieka (`diy run`) działają tylko skille z listy `[skills] allow`, a w przepływie zgodę daje `approve: [run_skill_script]`:

```toml
[skills]                                    # tylko w ~/.diy/config.toml
scripts = true                              # false wyłącza narzędzie run_skill_script
allow = ["pdf", "raport-*"]                 # skrypty tych skilli bez pytania (też w diy run)
timeout = 300                               # sekundy na jeden skrypt
```

Plik projektu może tylko wyłączyć skrypty (`[skills] scripts = false`). Skrypty działają z prawami Twojego konta, bez piaskownicy, tak jak komendy powłoki.

**Zależności skryptów.** Skrypty często potrzebują pakietów, których toolkit nie ma (np. `pypdf`, `openpyxl`). Toolkit czyta `requirements.txt` skilla i importy w jego plikach `.py` (bez uruchamiania kodu), a braki pokazują `diy skills add` i `diy doctor`. Instaluje je `diy skills deps`:

```bash
diy skills deps --check                     # czego brakuje skryptom wszystkich skilli
diy skills deps pdf                         # instalacja dla skilla pdf (pyta o potwierdzenie)
diy skills deps pdf --package pypdf -y      # konkretny pakiet, gdy nazwa z importu jest inna
```

Pakiety trafiają do `~/.diy/skill-deps/<skill>` (Windows: `C:\Users\<login>\.diy\skill-deps\<skill>`) przez `pip install --target`, tylko z gotowych wheeli i przez proxy i certyfikaty z `[network]`. Ten katalog trafia do `PYTHONPATH` tylko skryptów tego skilla oraz komend powłoki agenta, który ma ten skill (skille często podają gotowe fragmenty Pythona zamiast skryptów), więc środowisko toolkitu zostaje nietknięte. Agent nie instaluje pakietów sam: gdy czegoś brakuje, podaje Ci polecenie `diy skills deps <skill> --package <pakiet>`. Żeby usunąć zależności skilla, skasuj jego katalog. Po zmianie wersji Pythona `diy doctor` przypomni o ponownej instalacji.

**`allowed-tools` zawęża narzędzia.** Gdy agent przeczyta `SKILL.md` skilla z polem `allowed-tools`, do następnej Twojej wiadomości może użyć tylko narzędzi z tej listy, narzędzi do czytania plików, `write_todos` i `run_skill_script`. Inne wywołanie dostaje odmowę z listą dozwolonych narzędzi, a w czacie toolkit nie pyta Cię o nie o zgodę. `Bash` w tej liście oznacza pełną powłokę (`shell`), więc komendą da się np. zapisać plik; każda komenda i tak czeka na zgodę. Nazwy z Claude Code są tłumaczone: `Read` → `read_file`, `Write` → `write_file`, `Edit` → `edit_file`, `Bash(...)` → `shell`, `Glob`, `Grep`, `Task` → `task`. Skill bez tego pola niczego nie zawęża.

**Izolacja skilli:** agent z polem `skills` może czytać tylko pliki swoich skilli. Dotyczy to wszystkich narzędzi plikowych (`ls`, `read_file`, `glob`, `grep`, `read_pdf`), skilli projektu w `.diy/skills/` w katalogu roboczym, skilli użytkownika z `~/.diy/skills/` (także gdy `[access]` udostępnia `~/.diy`) i skilli innych agentów i podagentów. Ścieżki są sprawdzane po rozwiązaniu `..` i symlinków, a na Windows bez rozróżniania wielkości liter. To nie jest izolacja, gdy agent ma powłokę (`[shell]`): komenda może przeczytać każdy plik, do którego masz dostęp. Własne narzędzia z `.diy/tools/` też działają z Twoimi uprawnieniami.

**Serwery MCP** (wymagają `pip install "diy-agent-toolkit[mcp]"`) podłącza się w `config.toml`; ich narzędzia mają nazwy `<serwer>__<narzędzie>`:

```toml
[mcp_servers.fetch]
command = "uvx"
args = ["mcp-server-fetch"]
approve = false                     # domyślnie każde wywołanie narzędzia MCP czeka na zgodę

[mcp_servers.docs]
url = "https://example.com/mcp"     # serwer HTTP; transport = "sse" dla starszych serwerów
headers = { Authorization = "Bearer ${DOCS_TOKEN}" }   # ${...} z .env, sekret nie trafia do TOML
```

Serwery HTTP korzystają z ustawień proxy z sekcji `[network]`. Komunikaty serwerów lokalnych trafiają do `~/.diy/logs/mcp.log`.

#### Pluginy (`diy plugins`)

Plugin to paczka skilli, agentów, serwerów MCP, narzędzi i przepływów w jednym katalogu, w układzie pluginów Claude Code. Toolkit czyta części standardowe i dwa katalogi własne (`tools/`, `flows/`), których Claude Code nie zna i po prostu pomija, więc ten sam plugin działa w obu:

```
jira-tests/
  .claude-plugin/plugin.json   # name (= nazwa katalogu), version, description, author, license
  skills/<skill>/SKILL.md      # skille (standard Agent Skills)
  agents/<agent>.md            # agent Claude Code: nagłówek YAML (name, description, tools) + prompt
  agents/<agent>.toml          # albo agent w formacie toolkitu
  .mcp.json                    # {"mcpServers": {...}}
  tools/*.py                   # DIY: narzędzia @tool, tak jak w .diy/tools/
  flows/*.yaml                 # DIY: przepływy, tak jak w .diy/flows/
  requirements.txt             # DIY: pakiety potrzebne narzędziom z tools/
```

```bash
diy plugins add https://github.com/owner/diy-tools --plugin jira-tests   # z repozytorium (GitHub: zip, bez gita)
diy plugins add D:\VSProjects\diy-tools\plugins\jira-tests --link -g     # praca na żywo: bez kopiowania
diy plugins add plugin.zip                     # z archiwum; -g = ~/.diy/plugins/, bez -g = .diy/plugins/ projektu
diy plugins list                               # zainstalowane i podpięte pluginy
diy plugins deps jira-tests                    # zależności narzędzi z requirements.txt
diy plugins update jira-tests                  # pobierz ponownie ze źródła (--ref inna gałąź)
diy plugins remove jira-tests                  # usuń kopię albo odepnij podpięty katalog
```

Repozytorium z wieloma pluginami opisuje je w `.claude-plugin/marketplace.json` (`plugins: [{"name": "jira-tests", "source": "./plugins/jira-tests"}]`); wybór `--plugin` (można powtarzać) albo `--all`. Przed instalacją toolkit pokazuje skille, agentów, pliki narzędzi, przepływy i polecenia serwerów MCP pluginu i pyta o zgodę (`--yes` bez pytania). `--link` zapisuje tylko ścieżkę w `plugins/links.json`, więc zmiany w katalogu pluginu widać przy następnym uruchomieniu `diy`.

Jak toolkit rozumie elementy pluginu:

- **Narzędzia `tools/`**: każdy obiekt `@tool` na poziomie modułu, pliki `_*.py`, `test_*.py` i `conftest.py` są pomijane. Każdy plugin ma własny pakiet Pythona, więc wspólny kod importuj względnie: `from ._client import connect` (plik `tools/_client.py`). Import bez kropki (`import _client`) też działa, ale moduł trafia do wspólnej przestrzeni nazw i dwa pluginy z tą samą nazwą modułu się pomieszają (`diy tools list` i `diy doctor` ostrzegają). Katalog `tools/` jest na końcu `sys.path`, więc plik pluginu nie zasłoni pakietu z PyPI.
- **Zależności**: `diy plugins deps <plugin>` instaluje pakiety z `requirements.txt` (i brakujące importy) do `~/.diy/plugin-deps/<plugin>`, tylko gotowe wheele, przez proxy z `[network]`. Katalog trafia na koniec `sys.path` przy wczytywaniu narzędzi pluginu (pakiety toolkitu mają pierwszeństwo) i do `PYTHONPATH` serwerów MCP pluginu. Braki pokazują `diy plugins add` i `diy doctor`.
- **Agenci `.md`**: nazwy narzędzi Claude Code (`Read`, `Grep`, `Bash(...)`) są pomijane, bo agent toolkitu ma własne narzędzia plikowe; `mcp__serwer__narzędzie` staje się `serwer__narzędzie`. Pole `model` jest pomijane (agent używa profilu). Rozszerzenia toolkitu w nagłówku: `skills`, `subagents`, `approve`, `read_only`, `profile`.
- **Serwery MCP `.mcp.json`**: działają `${CLAUDE_PLUGIN_ROOT}` (katalog pluginu), `${CLAUDE_PLUGIN_DATA}` (`~/.diy/plugin-data/<plugin>`), `${CLAUDE_PROJECT_DIR}`, `${DIY_PYTHON}` (Python, w którym działa toolkit) i `${ZMIENNA:-domyślna}`. `${user_config.api_token}` z pluginu `jira-tests` czyta zmienną `JIRA_TESTS_API_TOKEN` z `.env`. Serwer z `config.toml` o tej samej nazwie wygrywa.
- **Pomijane z ostrzeżeniem**: komendy (`commands/`), hooki, serwery LSP, `bin/`, style odpowiedzi, `userConfig`. Skille dostają zwykłą izolację skilli: agent z polem `skills` nie czyta skilli innych pluginów.

Kolejność (późniejsze wygrywa): pluginy użytkownika, `~/.diy/`, pluginy projektu, `.diy/` projektu. Konflikt nazw z udziałem pluginu pokazuje `diy tools list`. Kod pluginów projektu (narzędzia, serwery MCP, przepływy) działa tylko w zaufanym katalogu, tak jak `.diy/tools/`; skille i agenci pluginu działają zawsze. Błąd w pluginie (np. zły JSON albo wyjątek w narzędziu) nie zatrzymuje toolkitu: trafia do ostrzeżeń.

**Bezpieczeństwo:** narzędzia i serwery MCP to kod uruchamiany z Twoimi uprawnieniami. Narzędzia i serwery MCP z katalogu `.diy/` projektu wczytują się dopiero, gdy uznasz katalog za zaufany: czat pyta o to przy pierwszym uruchomieniu, a `diy run` pomija je z ostrzeżeniem. Zaufanie nadaje `diy tools trust` (albo `diy new` w tym katalogu). Agent nie może zmieniać plików skilli.

### 5. Zadania i automatyzacje bez czatu

```bash
diy run "Podsumuj pliki .md w tym katalogu i zapisz wynik w podsumowanie.md"
diy run -p ollama "Wypisz pliki"            # inny profil
diy run -m gpt-6-luna "..."                 # inny model z tego samego profilu
diy run --json "..."                        # wynik, wywołania narzędzi i zużycie tokenów jako JSON
diy run --read-only "..."                   # agent tylko czyta pliki
diy run -C ścieżka/do/projektu "..."        # inny katalog roboczy
echo "zadanie" | diy run -                  # zadanie ze standardowego wejścia
```

Agent widzi tylko katalog roboczy (ścieżki z `..` są blokowane) i nie może czytać ani zmieniać plików `.env`. Komendy powłoki i katalogi spoza workspace włącza się osobno (zob. [Bezpieczeństwo](#7-bezpieczeństwo-komendy-powłoki-katalogi-i-dziennik)). Plik `AGENTS.md` w katalogu roboczym jest wczytywany jako pamięć projektu. Postęp (wywołania narzędzi) trafia na stderr, wynik na stdout. Kody wyjścia: 0 sukces, 1 nieoczekiwany błąd, 2 błąd konfiguracji lub argumentów, 3 błąd dostawcy modelu, 130 przerwanie. Opcja `--debug` pokazuje pełny ślad błędu.

#### Przepływy

Przepływ to plik YAML z parametrami i krokami. Kroki to wywołania narzędzi bez modelu (`tool`), zadania dla agenta (`agent`) albo funkcje Pythona (`python`). Wynik kroku jest dostępny dla kolejnych przez `${{ steps.<id>.output }}` (po polsku też `${{ kroki.<id>.wynik }}`), a parametry przez `${{ inputs.<nazwa> }}`.

```yaml
# .diy/flows/kursy.yaml
name: kursy
description: Kursy walut i krótki komentarz
inputs:
  waluty: {type: array, default: [EUR, USD]}
  zapisz: {type: boolean, default: false}
approve: [write_file]              # zgody dla pracy bez człowieka
steps:
  - id: kurs
    tool: kurs_walut               # narzędzie z .diy/tools/ lub serwera MCP
    for_each: ${{ inputs.waluty }} # pętla; element to item, numer to index
    with: {waluta: "${{ item }}"}
    retry: 2                       # ponów do 2 razy (z odstępem)
  - id: komentarz
    agent: default
    read_only: true
    prompt: "Skomentuj krótko kursy: ${{ steps.kurs.output }}"
  - id: zapis
    python: skrypty/zapis.py:zapisz        # funkcja Pythona, ścieżka względem pliku przepływu
    when: ${{ inputs.zapisz }}             # warunek
    with: {tekst: "${{ steps.komentarz.output }}"}
    on_error: continue                     # albo krok (lub lista kroków) przy błędzie
output: ${{ steps.komentarz.output }}
```

```bash
diy new flow raport-dzienny                       # szkielet z przykładem (.diy/flows/)
diy new flow raport --python                      # przepływ w Pythonie (funkcja z @flow)
diy new flow raport --opis "Co rano podsumuj nowe pliki z dane/ do raport.md"  # pisze agent
diy run kursy.yaml --input zapisz=tak             # uruchom plik z parametrami
diy run kursy --input-file dane.json              # przepływ z .diy/flows po nazwie, parametry z JSON
diy flow validate kursy                           # sprawdzenie bez uruchamiania
diy flow show kursy --json                        # parametry jako schemat JSON
diy flow list                                     # przepływy w .diy/flows i ~/.diy/flows
diy flow runs                                     # historia przebiegów; diy flow runs <id> = szczegóły
diy flow schedule kursy --at 7:30 --days pn,wt,sr,cz,pt   # wpis crontab albo schtasks
diy flow schedule kursy --every 15m --system all          # oba warianty naraz
```

Przepływ działa bez człowieka: nic nie pyta w terminalu. Narzędzie lub operacja agenta, która w czacie czeka na zgodę (np. zapis pliku), musi mieć zgodę w pliku (`approve: [write_file]`, dla całego przepływu albo w kroku; działają wzorce `*`). Bez niej przebieg zatrzymuje się przed wykonaniem tej operacji z kodem 4 i podpowiedzią, co dopisać. Wyjątkiem są komendy powłoki: bez `approve: [shell]` agent może uruchamiać tylko komendy z listy dozwolonych, a inne dostają odmowę, ale przebieg trwa dalej. Kody wyjścia przepływu: 0 sukces, 1 błąd kroku, 2 błąd w pliku, parametrach lub konfiguracji, 3 błąd dostawcy modelu, 4 brak zgody, 130 przerwanie.

Każdy przebieg ma log w `~/.diy/runs/<data>-<przepływ>/run.json`: parametry, wejście, wynik, czas i liczbę prób każdego kroku, wywołania narzędzi agenta i wynik końcowy. Log zapisuje się po każdym kroku, więc po awarii widać, gdzie przebieg stanął.

Przepływ w Pythonie, gdy potrzebujesz zwykłej logiki (pętle, warunki, własne funkcje). Toolkit uruchamia funkcję jako graf LangGraph, a każde wywołanie `ctx` jest krokiem w logu:

```python
from typing import Annotated
from diy_agent_toolkit import flow


@flow(approve=["write_file"])
def raport(katalog: Annotated[str, "Katalog z plikami"] = "dane", *, ctx) -> str:
    """Podsumowanie plików z katalogu."""
    pliki = ctx.tool("lista_plikow", katalog=katalog)
    if not pliki:
        return "Brak plików."
    return ctx.agent(f"Podsumuj pliki {pliki} i zapisz raport.md", retry=1)
```

Przepływy z `.diy/flows/` projektu są widoczne (po nazwie, w `diy flow list`), gdy katalog jest zaufany, bo mogą uruchamiać kod Pythona. Plik podany ścieżką uruchamia się zawsze. W cronie i Harmonogramie zadań klucze API trzymaj w `~/.diy/.env` (magazyn haseł bywa dla nich niedostępny).

### 6. Serwer MCP

Wymaga dodatku: `pip install "diy-agent-toolkit[mcp]"`. Serwer wystawia przepływy (`.diy/flows/`, `~/.diy/flows/`) i własne narzędzia (`.diy/tools/`, `~/.diy/tools/`) jako narzędzia MCP. Parametry przepływu stają się schematem argumentów, a narzędzie z `@tool` ma schemat z sygnatury funkcji.

```bash
diy mcp list -C D:\projekty\ksiegowy        # co serwer wystawi (i co jest ukryte)
diy mcp config claude-desktop -C D:\projekty\ksiegowy   # fragment konfiguracji klienta
diy mcp config vscode -C ...                  # także: cursor, claude-code
diy mcp -C D:\projekty\ksiegowy             # serwer na stdio (tak uruchamia go klient)
```

Wklej wypisany fragment do konfiguracji klienta (polecenie podpowiada, do którego pliku) i uruchom klienta ponownie. Klient startuje serwer w swoim katalogu, dlatego konfiguracja zawsze ma `-C <katalog projektu>`. Projekt musi być zaufany (`diy tools trust`), inaczej jego narzędzia i przepływy są pominięte. Zewnętrzne serwery z `[mcp_servers]` nie są przekazywane dalej. Po zmianie przepływów lub narzędzi zrestartuj serwer w kliencie.

Jak działa wywołanie:

- Każde wywołanie jest niezależne: wejście, wynik i log przebiegu w `~/.diy/runs/` (także dla pojedynczego narzędzia). `diy flow runs` pokazuje historię.
- O zgodę na wywołanie pyta klient MCP (np. Claude Desktop), więc serwer już nie pyta o samo narzędzie.
- Gdy przepływ w trakcie potrzebuje zgody, której nie ma w pliku (`approve`), albo pyta użytkownika (`ctx.ask("Pytanie?", choices=[...])` w przepływie Pythona), serwer pyta człowieka przez klienta (MCP elicitation). Klient bez tej funkcji dostaje błąd z kodem 4 i podpowiedzią, jak w `diy run`.
- Postęp kroków przepływu trafia do klienta jako powiadomienia o postępie.

Ukrywanie: `mcp: false` w pliku przepływu, `@flow(mcp=False)`, `@tool(mcp=False)` albo w `config.toml`:

```toml
[mcp_server]
hide = ["test_*", "skasuj"]      # wzorce nazw do ukrycia
# only = ["raport*"]             # albo: pokaż tylko te
```

#### Serwer po HTTPS z tokenem

Gdy klient nie może uruchomić procesu albo chcesz jeden serwer dla kilku klientów, uruchom go jako usługę HTTP (transport streamable HTTP):

```bash
diy mcp --http -C D:\projekty\ksiegowy   # https://127.0.0.1:8765/mcp
diy mcp token                             # token (nagłówek Authorization: Bearer <token>)
diy mcp config vscode --http              # fragment dla VS Code (zapyta o token)
diy mcp config cursor --http              # fragment dla Cursora (z tokenem w pliku)
```

Serwer działa tylko po HTTPS i odrzuca żądania bez tokenu (401). Domyślnie słucha na `127.0.0.1`, czyli tylko ten komputer. Token jest tworzony przy pierwszym uruchomieniu i zapisany w `~/.diy/.env` (`DIY_MCP_TOKEN`); nowy daje `diy mcp token --new`. Claude Desktop łączy się z lokalnymi serwerami tylko przez stdio, więc dla niego użyj zwykłego `diy mcp config claude-desktop`.

Certyfikat: przy pierwszym `diy mcp --http` toolkit tworzy w `~/.diy/mcp/` lokalne CA (`ca.pem`) i podpisany nim certyfikat serwera (`server.pem`, `server-key.pem`) dla `localhost`, `127.0.0.1` i nazwy komputera. Nie trzeba OpenSSL ani innych programów. Klucz prywatny CA nie jest nigdzie zapisywany, więc po utworzeniu certyfikatu nikt nie podpisze nim certyfikatu dla innej strony. Dzięki temu dodanie CA do zaufanych nie otwiera drogi do podszywania się. Klient musi ufać `ca.pem`, bo certyfikat nie pochodzi z publicznego urzędu. `diy mcp cert` pokazuje szczegóły i polecenia:

```bash
diy mcp cert                                   # ścieżki, odcisk SHA-256, jak zaufać
certutil -user -addstore Root %USERPROFILE%\.diy\mcp\ca.pem   # Windows, bieżący użytkownik (system zapyta o potwierdzenie)
# klienci na Node.js (VS Code, Cursor): zmienna NODE_EXTRA_CA_CERTS=<ścieżka do ca.pem>
diy mcp cert --new --host moj-komputer.firma.local   # nowy certyfikat z dodatkową nazwą
```

Gdy coś nie działa:

- VS Code wczytuje certyfikaty z magazynu Windows przy starcie okna. Po imporcie nowego CA (także po `diy mcp cert --new`) zrób `Developer: Reload Window`.
- `fetch failed: AggregateError` w logu klienta oznacza, że serwer nie działa albo adres jest zły. Domyślny adres to `https://127.0.0.1:8765/mcp`.
- curl na Windows: dodaj `--noproxy "*"` (za proxy firmowym) i `--ssl-no-revoke` (lokalne CA nie ma listy odwołań). Bez tokenu odpowiedź to 401.

Część klientów odrzuca certyfikaty spoza publicznych urzędów mimo dodania CA. Wtedy użyj własnego certyfikatu, np. wydanego przez firmowe CA, któremu komputery w firmie już ufają:

```bash
diy mcp --http --cert C:\certs\serwer.pem --key C:\certs\serwer.key
```

albo na stałe w `~/.diy/config.toml` (ustawienia sieci tylko w pliku użytkownika, nie projektu):

```toml
[mcp_server]
host = "127.0.0.1"        # "0.0.0.0" = dostępny z sieci (chroni go wtedy tylko token)
port = 8765
cert = "C:/certs/serwer.pem"
key = "C:/certs/serwer.key"
# hosts = ["moj-komputer.firma.local"]          # dodatkowe nazwy w certyfikacie z toolkitu
# allowed_hosts = ["moj-komputer.firma.local"]  # nagłówki Host przyjmowane poza localhostem
```

### 7. Bezpieczeństwo: komendy powłoki, katalogi i dziennik

Domyślnie agent nie uruchamia komend i widzi tylko katalog roboczy. Więcej uprawnień daje się w pliku użytkownika `~/.diy/config.toml` albo opcjami `diy chat` i `diy run`. Plik projektu `.diy/config.toml` może je tylko wyłączyć (`[shell] enabled = false`), żeby obce repozytorium nie dało sobie dostępu do komputera.

```toml
[shell]
enabled = true                              # narzędzie shell: komendy w katalogu roboczym
allow = ["git status", "git diff*", "pytest*", "python -m pytest*"]   # bez pytania, * = dowolny ciąg
timeout = 120                               # sekundy na jedną komendę

[access]
read = ["D:/dane"]                          # agent widzi jako /zewn/dane/ (tylko odczyt)
write = ["D:/wyniki"]                       # /zewn/wyniki/ (odczyt i zapis; w czacie zapis za zgodą)

[log]
tools = true                                # dziennik wywołań narzędzi (domyślnie włączony)
```

```bash
diy chat --shell                            # powłoka tylko na tę rozmowę (lista allow z config.toml)
diy run --add-dir D:/dane "Podsumuj pliki z /zewn/dane"
diy run --add-dir-write D:/wyniki --shell "Uruchom testy i zapisz raport w /zewn/wyniki"
```

- **W czacie** każda komenda spoza listy `allow` czeka na zgodę (t / n / z = zawsze ta sama komenda w tej sesji). Komendy, które sklejają kilka poleceń albo przekierowują wyjście (`&&`, `|`, `;`, `>`, `` ` ``, `$(...)`), zawsze pytają, nawet gdy zaczynają się od dozwolonej: `git status && del x` nie przejdzie jako `git status*`.
- **W `diy run` i w przepływach** nikt nie zatwierdza, więc działają tylko komendy z listy; inne agent dostaje z odmową. W przepływie `approve: [shell]` daje zgodę na wszystkie komendy.
- Komendy działają w powłoce systemu (Windows: `cmd.exe`, macOS i Linux: `sh`) z katalogiem roboczym jako bieżącym, **bez piaskownicy**: mają prawa Twojego konta. Nie widzą kluczy API, tokenów ani haseł proxy ze zmiennych środowiskowych.
- Katalogi spoza workspace agent widzi pod `/zewn/<nazwa>/` (nazwa to ostatni człon ścieżki). Pliki `.env` są w nich tak samo zablokowane.
- **Dziennik**: każde wywołanie narzędzia (czat, `diy run`, przepływy, serwer MCP, `diy tools test`), także odrzucone, to linia JSON w `~/.diy/logs/tools-RRRR-MM.jsonl`: czas, źródło, narzędzie, argumenty (długie skrócone, wartości typu `api_key`, `token`, `password` zamaskowane), wynik i czas trwania.

```bash
diy tools log                               # ostatnie 20 wpisów
diy tools log -n 100 --tool shell           # tylko komendy powłoki
diy tools log --status rejected --json      # odrzucone, jako JSON
```

## Rozwój

Wymagany Python 3.11 lub nowszy.

```bash
python -m venv .venv
lub
py -3.13 -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"

pytest --cov          # testy (bez sieci i bez klucza API: atrapa modelu)
pytest -m local       # testy z prawdziwą Ollamą (zob. model lokalny w Dockerze)
ruff check .          # lint
ruff format .         # formatowanie
mypy                  # typy
python -m build       # wheel i sdist w dist/
```

CI (GitHub Actions) przy każdym PR uruchamia lint i testy (Linux: Python 3.11 i 3.14, Windows: 3.11, macOS: 3.14) i buduje wheel. Instalacja wheela w czystym środowisku na trzech systemach działa przy push do `main`, na żądanie i przy wydaniu. Tag `v*` (np. `v1.0.0`) buduje wheel i sdist i tworzy z nich wydanie w GitHub Releases.

**Wydanie nowej wersji.** Zmień `__version__` w `src/diy_agent_toolkit/__init__.py`, dopisz zmiany w [CHANGELOG.md](CHANGELOG.md), scal do `main`, a potem utwórz i wypchnij tag: `git tag v1.0.0` i `git push origin v1.0.0`.

**Zmiana nazwy polecenia.** Robocza nazwa `diy` jest w dwóch miejscach: klucz w `[project.scripts]` w `pyproject.toml` i stała `COMMAND_NAME` w `src/diy_agent_toolkit/__init__.py` (test pilnuje, żeby były zgodne). W CI nazwa występuje jeszcze w kroku instalacji wheela w `.github/workflows/ci.yml`.

## Dokumentacja

- [docs/samouczek.md](docs/samouczek.md): samouczek od instalacji do własnego narzędzia, agenta, przepływu i serwera MCP ([English: docs/tutorial.md](docs/tutorial.md)).
- [examples/kursy-walut](examples/kursy-walut/): gotowy projekt z samouczka.
- [README.en.md](README.en.md): ten dokument po angielsku.
- [docs/plan.md](docs/plan.md): cel i zakres, stan technologii, architektura, etapy prac, ryzyka i otwarte pytania.
- [docs/wymagania.md](docs/wymagania.md): wymagania funkcjonalne (F-01..F-66) i niefunkcjonalne (N-01..N-33).

- [CHANGELOG.md](CHANGELOG.md): lista zmian w kolejnych wersjach.

## Licencja

[MIT](LICENSE).

