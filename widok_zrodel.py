"""Etykiety wieku i stanu źródła do panelu. Nie zmieniają sygnału ani mediany."""

from __future__ import annotations

import math

from cenzura import krotki_blad


def tekst_wieku(wiek_s: float | None) -> str:
    """Wiek ostatniej poprawnej ceny po polsku. None zostaje brakiem."""
    if isinstance(wiek_s, bool) or not isinstance(wiek_s, (int, float)):
        return "brak"
    if not math.isfinite(wiek_s):
        return "brak"
    if wiek_s < 0:
        return "sprawdź zegar"
    if wiek_s < 10:
        return f"{wiek_s:.1f} s".replace(".", ",")
    if wiek_s < 60:
        return f"{int(wiek_s)} s"
    if wiek_s < 3600:
        minuty = int(wiek_s // 60)
        sekundy = int(wiek_s % 60)
        if sekundy and minuty < 10:
            return f"{minuty} min {sekundy} s"
        return f"{minuty} min"
    godziny = int(wiek_s // 3600)
    reszta = int((wiek_s % 3600) // 60)
    if reszta:
        return f"{godziny} godz. {reszta} min"
    return f"{godziny} godz."


def pola_widoku(
    *,
    cena_ok: bool,
    blad: str,
    aktualne: bool,
    referencyjna: bool,
    coingecko: bool,
    wiek_s: float | None,
    pobrano_utc: str | None,
) -> dict:
    """Krótki kod stanu, polski opis i wiek. Błąd z ceną zostawia ostatnią cenę."""
    tekst = " ".join(str(blad or "").split())
    if not cena_ok:
        if tekst in ("", "oczekuje"):
            kod, opis = "oczekuje", "oczekuje"
        elif tekst == "niedostępne":
            kod, opis = "niedostepne", "niedostępne"
        else:
            kod, opis = "blad", "błąd"
        szczegol = "" if kod != "blad" else krotki_blad(tekst)
    elif tekst:
        kod, opis = "blad", "błąd, ostatnia cena"
        szczegol = krotki_blad(tekst)
    elif coingecko and referencyjna:
        kod, opis = ("odniesienie", "odniesienie") if aktualne else ("nieaktualne", "nieaktualne")
        szczegol = ""
    elif coingecko:
        kod, opis = ("swieze", "świeże") if aktualne else ("nieaktualne", "nieaktualne")
        szczegol = ""
    elif aktualne:
        kod, opis = "swieze", "świeże"
        szczegol = ""
    else:
        kod, opis = "nieswieze", "nieświeże"
        szczegol = ""
    znacznik = pobrano_utc if isinstance(pobrano_utc, str) and pobrano_utc.strip() else None
    return {
        "stan_kod": kod,
        "stan_opis": opis,
        "stan_szczegol": szczegol,
        "wiek_tekst": tekst_wieku(wiek_s),
        "pobrano_utc": znacznik,
    }
