# Samouczek: od instalacji do własnej automatyzacji

W około 20 minut zbudujesz mały projekt „kursy walut”:

1. zainstalujesz i skonfigurujesz toolkit,
2. porozmawiasz z agentem o plikach w katalogu,
3. napiszesz własne narzędzie (kurs waluty z API NBP) i je przetestujesz,
4. dodasz agenta-analityka,
5. zbudujesz przepływ, który da się uruchamiać z harmonogramu,
6. udostępnisz go w Claude Desktop lub VS Code jako narzędzie MCP.

Gotowy wynik jest w [examples/kursy-walut](../examples/kursy-walut/). English version: [tutorial.md](tutorial.md).

Polecenia są pokazane dla PowerShella na Windows. Na macOS i Linux działają tak samo; różni się tylko aktywacja środowiska wirtualnego.

## 0. Czego potrzebujesz

- Pythona 3.11 lub nowszego (`python --version`; na Windows także `py -3.13 --version`). Nic więcej nie trzeba instalować: żadnego kompilatora, Node.js ani Dockera.
- Klucza API dostawcy (OpenAI, Anthropic albo Mistral AI) **albo** modelu lokalnego w Ollamie lub LM Studio.

## 1. Instalacja

```powershell
mkdir kursy; cd kursy
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install "diy_agent_toolkit-1.1.0-py3-none-any.whl[mcp,pdf]"
diy --version
```

Plik `.whl` pobierzesz z zakładki Releases repozytorium na GitHubie (po publikacji na PyPI wystarczy `pip install "diy-agent-toolkit[mcp,pdf]"`). Dodatki są opcjonalne: `[mcp]` jest potrzebny w kroku 6, `[pdf]` pozwala czytać PDF-y modelom, które same tego nie umieją.

## 2. Konfiguracja

```powershell
diy init
```

Kreator pyta o dostawcę, model i klucz API, potem o proxy (jeśli pracujesz w sieci firmowej), i na końcu wysyła do modelu zapytanie testowe. Klucz trafia do `~/.diy/.env`, a profil do `~/.diy/config.toml`.

Model lokalny? Uruchom Ollamę lub LM Studio i wybierz je w kreatorze. Nie potrzebujesz wtedy klucza ani karty graficznej: instrukcja Ollamy w Dockerze na samym procesorze jest w [README](../README.md#model-lokalny-w-dockerze-ollama-na-cpu).

Sprawdź, czy wszystko gra:

```powershell
diy doctor
```

Każdy wiersz z `✗` ma pod spodem podpowiedź (`→`), co poprawić.

## 3. Pierwsza rozmowa

Utwórz plik z notatką i otwórz czat w katalogu projektu:

```powershell
"Waluty do obserwowania: EUR, USD, CHF. Raport co rano." | Out-File notatki.txt -Encoding utf8
diy
```

Napisz: `Przeczytaj @notatki.txt i zapisz listę walut w waluty.md`.

- `@notatki.txt` dołącza plik do wiadomości (po wpisaniu `@` pojawiają się podpowiedzi).
- Przed zapisem `waluty.md` zobaczysz diff i pytanie: **t** (tak), **n** (nie), **z** (zawsze w tej sesji).
- **Esc** przerywa odpowiedź, `/help` pokazuje polecenia, `/exit` (albo Ctrl+D) kończy.

Rozmowa jest zapisana. `diy -c` wraca do ostatniej w tym katalogu.

Agent widzi tylko katalog projektu i nie czyta plików `.env`. Komend powłoki domyślnie nie uruchamia.

## 4. Własne narzędzie

Agent nie zna aktualnych kursów walut, więc damy mu narzędzie:

```powershell
diy new tool kurs_walut
```

Powstały dwa pliki: `.diy/tools/kurs_walut.py` (narzędzie z przykładem) i `.diy/tools/test_kurs_walut.py` (testy). Podmień zawartość `kurs_walut.py`:

```python
from typing import Annotated, Any

from diy_agent_toolkit import http_client, tool

NBP_URL = "https://api.nbp.pl/api/exchangerates/rates/a/{code}/?format=json"


def odczytaj_kurs(dane: dict[str, Any]) -> dict[str, Any]:
    rate = dane["rates"][0]
    return {"waluta": dane["code"], "kurs": rate["mid"], "data": rate["effectiveDate"]}


@tool
def kurs_walut(
    waluta: Annotated[str, "Trzyliterowy kod waluty, np. EUR, USD, CHF"],
) -> dict[str, Any]:
    """Zwraca aktualny średni kurs waluty w złotych (tabela A NBP) i datę notowania."""
    code = waluta.strip().lower()
    if len(code) != 3 or not code.isalpha():
        raise ValueError(f"Kod waluty to trzy litery, np. EUR (podano {waluta!r}).")
    with http_client() as client:
        response = client.get(NBP_URL.format(code=code))
        response.raise_for_status()
        return odczytaj_kurs(response.json())
```

Na co zwrócić uwagę:

- Model wybiera narzędzie po **nazwie funkcji, docstringu i opisach parametrów** (`Annotated[str, "..."]`). Pisz je konkretnie.
- `http_client()` to klient HTTP z Twoimi ustawieniami proxy i certyfikatów, więc narzędzie zadziała też w firmie.
- Narzędzie, które coś zmienia (wysyła mail, kasuje dane), oznacz `@tool(risky=True)`: w czacie każde wywołanie poczeka na zgodę.

Teraz testy. Podmień `test_kurs_walut.py`:

```python
from kurs_walut import odczytaj_kurs


def test_odczytaj_kurs() -> None:
    dane = {"code": "EUR", "rates": [{"effectiveDate": "2026-12-09", "mid": 4.2311}]}
    assert odczytaj_kurs(dane) == {"waluta": "EUR", "kurs": 4.2311, "data": "2026-12-09"}
```

i uruchom:

```powershell
diy tools test kurs_walut                  # testy, bez modelu i bez sieci
diy tools test kurs_walut --arg waluta=EUR # prawdziwe wywołanie
```

Gdy narzędzie działa, agent widzi je od razu: `diy run "Ile złotych kosztuje 250 EUR?"`. Na liście kroków pojawi się `→ kurs_walut(waluta='EUR')`.

Wolisz, żeby kod napisał model? `diy new tool kurs_walut --opis "Pobiera średni kurs waluty z API NBP dla kodu, np. EUR"`. Toolkit zapisze narzędzie dopiero wtedy, gdy przejdą jego testy. Kod i tak przejrzyj.

## 5. Pamięć projektu i własny agent

Zasady, które mają obowiązywać w każdej rozmowie, wpisz do `AGENTS.md` w katalogu projektu:

```markdown
Kwoty podajemy w złotych z dwoma miejscami po przecinku. Źródłem kursów jest NBP (tabela A).
```

Agent to plik TOML z opisem, instrukcją i listą narzędzi:

```powershell
diy new agent analityk
```

W `.diy/agents/analityk.toml` zostaw:

```toml
description = "Odpowiada na pytania o kursy walut i przelicza kwoty na złote"
prompt = """
Jesteś analitykiem walutowym. Kursy bierz wyłącznie z narzędzia kurs_walut, nigdy z pamięci.
Podawaj kurs z datą notowania.
"""
tools = ["kurs_walut"]
read_only = true
```

```powershell
diy run analityk "Co jest droższe: 100 CHF czy 110 USD?"
diy chat --agent analityk                 # albo czat z tym agentem
diy tools list                            # wszystko, co widzi toolkit
```

## 6. Przepływ: automatyzacja bez czatu

Przepływ to plik YAML z krokami. Kroki `tool` działają bez modelu (szybko i za darmo), kroki `agent` dają zadanie modelowi.

```powershell
diy new flow kursy
```

Podmień `.diy/flows/kursy.yaml`:

```yaml
name: kursy
description: Kursy walut z NBP i krótki komentarz
inputs:
  waluty: {type: array, default: [EUR, USD, CHF]}
steps:
  - id: kurs
    tool: kurs_walut
    for_each: ${{ inputs.waluty }}     # krok dla każdej waluty
    with: {waluta: "${{ item }}"}
    retry: 2                           # błąd sieci? spróbuj jeszcze raz
  - id: komentarz
    agent: default
    read_only: true
    prompt: >
      Oto kursy z NBP: ${{ steps.kurs.output }}.
      Napisz po polsku dwa zdania podsumowania z datą notowania.
output: ${{ steps.komentarz.output }}
```

```powershell
diy flow validate kursy                   # sprawdzenie bez uruchamiania
diy run kursy                             # domyślne waluty
diy run kursy --input waluty=EUR,GBP      # inne waluty
diy run kursy --json                      # wynik jako JSON (dla skryptów)
diy flow runs                             # historia przebiegów z czasami kroków
```

Przepływ nigdy nie pyta w terminalu. Gdy krok agenta chce zrobić coś, co w czacie wymaga zgody (np. zapisać plik), musisz dać zgodę w pliku: `approve: [write_file]`. Bez niej przebieg zatrzyma się z kodem wyjścia 4 i podpowiedzią.

Uruchamianie co rano:

```powershell
diy flow schedule kursy --at 8:00 --days pn,wt,sr,cz,pt
```

Polecenie niczego samo nie instaluje: wypisuje gotowe polecenie `schtasks` dla Harmonogramu zadań Windows (uruchom je w `cmd`) albo linię do `crontab -e` (macOS, Linux). Klucze API trzymaj w `~/.diy/.env`, bo harmonogram nie widzi zmiennych z Twojej sesji.

## 7. Serwer MCP: Twoje narzędzia w Claude Desktop i VS Code

Przepływy i narzędzia projektu mogą być narzędziami w innych programach:

```powershell
diy tools trust                                 # katalog jest zaufany (tu: już po diy new)
diy mcp list                                    # co zobaczy klient
diy mcp config claude-desktop                   # albo: vscode, cursor, claude-code
```

Wklej wypisany fragment do pliku konfiguracji klienta (polecenie podpowiada, gdzie on jest) i uruchom klienta ponownie. W Claude Desktop pojawią się narzędzia `kurs_walut` i `kursy`. Klient pyta o zgodę przed każdym wywołaniem, a każde wywołanie ma log w `diy flow runs`.

Serwer po HTTPS z tokenem (dla kilku klientów naraz) opisuje [README](../README.md#serwer-po-https-z-tokenem).

## Co dalej

- **Skille**: `diy new skill raport-tygodniowy` tworzy `SKILL.md` z instrukcjami, które agent czyta, gdy pasują do zadania.
- **Serwery MCP innych firm** jako narzędzia agenta: sekcja `[mcp_servers]` w `config.toml`.
- **Komendy powłoki i katalogi spoza projektu**: sekcje `[shell]` i `[access]`, opcje `--shell` i `--add-dir`.
- **PDF-y**: `@umowa.pdf` w czacie; z dodatkiem `[pdf]` także dla modeli lokalnych.
- Pełny opis poleceń i ustawień: [README](../README.md).
