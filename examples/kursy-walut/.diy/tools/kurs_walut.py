"""Przykładowe narzędzie: średni kurs waluty z API Narodowego Banku Polskiego.

Agent widzi funkcję z dekoratorem @tool. http_client() to klient HTTP z ustawieniami
proxy i certyfikatów z sekcji [network], więc narzędzie działa też w sieci firmowej.
Sprawdzenie bez modelu i bez sieci: diy tools test kurs_walut
Wywołanie z siecią:                 diy tools test kurs_walut --arg waluta=EUR
"""

from typing import Annotated, Any

from diy_agent_toolkit import http_client, tool

NBP_URL = "https://api.nbp.pl/api/exchangerates/rates/a/{code}/?format=json"


def odczytaj_kurs(dane: dict[str, Any]) -> dict[str, Any]:
    """Wyciąga z odpowiedzi NBP kod waluty, kurs i datę (osobno, żeby dało się to testować)."""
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
        if response.status_code == 404:
            raise ValueError(f"NBP nie podaje kursu waluty {waluta.upper()} w tabeli A.")
        response.raise_for_status()
        return odczytaj_kurs(response.json())
