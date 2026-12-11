# Przykład: kursy walut

Gotowy projekt z [samouczka](../../docs/samouczek.md) ([English tutorial](../../docs/tutorial.md)):
własne narzędzie, agent i przepływ.

| Plik | Co to jest |
| --- | --- |
| `.diy/tools/kurs_walut.py` | narzędzie `kurs_walut`: kurs waluty z API NBP |
| `.diy/tools/test_kurs_walut.py` | testy narzędzia bez sieci |
| `.diy/agents/analityk.toml` | agent, który odpowiada na pytania o kursy |
| `.diy/flows/kursy.yaml` | przepływ: kursy kilku walut i komentarz |
| `AGENTS.md` | pamięć projektu, wczytywana do każdej rozmowy |

```bash
cd examples/kursy-walut
diy tools trust                       # narzędzia projektu to kod: zaufaj katalogowi
diy tools test kurs_walut             # testy bez sieci i bez modelu
diy tools test kurs_walut --arg waluta=EUR
diy run analityk "Ile złotych kosztuje 250 EUR?"
diy run kursy --input waluty=EUR,CHF
diy mcp list                          # co zobaczy klient MCP
```
