"""Testy narzędzia kurs_walut bez sieci: diy tools test kurs_walut."""

from kurs_walut import kurs_walut, odczytaj_kurs

PRZYKLAD = {
    "table": "A",
    "currency": "euro",
    "code": "EUR",
    "rates": [{"no": "238/A/NBP/2026", "effectiveDate": "2026-12-09", "mid": 4.2311}],
}


def test_odczytaj_kurs() -> None:
    assert odczytaj_kurs(PRZYKLAD) == {"waluta": "EUR", "kurs": 4.2311, "data": "2026-12-09"}


def test_zly_kod_bez_sieci() -> None:
    try:
        kurs_walut.invoke({"waluta": "euro"})
    except ValueError as exc:
        assert "trzy litery" in str(exc)
    else:
        raise AssertionError("oczekiwano błędu dla złego kodu")
