"""Alert Telegram, gdy Jupiter rozjeżdża się z medianą Binance, OKX i Krakena.

Wyłączony, dopóki PANEL_ROZJAZD_ALERT nie jest równe 1.
Świeżość bierze próg 2,5 s. Nieświeża cena nie uruchamia alertu.
Wysyłka idzie w osobnym wątku i nie wchodzi w porównanie co 400 ms.
"""

from __future__ import annotations

import csv
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from network_alert import _fmt_warsaw, _send_telegram
from sciezki import katalog_historia


PROG_PCT = 0.5
MIN_S = 30.0
COOLDOWN_S = 900.0
ZRODLA = ("Jupiter", "Binance", "OKX", "Kraken")
POLA = (
    "czas_utc",
    "jupiter",
    "binance",
    "okx",
    "kraken",
    "mediana",
    "rozjazd",
    "prog",
    "trwanie_s",
)

_lock = threading.Lock()
_zapis_lock = threading.Lock()
_stan = {"od": None, "ostatni_alert": None}
_watki: list[threading.Thread] = []


def odczytaj_dodatnia(nazwa: str, domyslna: float) -> float:
    """Pusta zmienna zostawia domyślną. Inna wartość musi być dodatnia i skończona."""
    surowe = os.environ.get(nazwa)
    if surowe is None or not str(surowe).strip():
        return domyslna
    try:
        wartosc = float(str(surowe).strip().replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(f"{nazwa} musi być dodatnią, skończoną liczbą") from None
    if isinstance(wartosc, bool) or not math.isfinite(wartosc) or wartosc <= 0:
        raise ValueError(f"{nazwa} musi być dodatnią, skończoną liczbą")
    return wartosc


def alert_wlaczony() -> bool:
    return os.environ.get("PANEL_ROZJAZD_ALERT", "").strip() == "1"


def wczytaj_konfiguracje() -> dict:
    prog_pct = odczytaj_dodatnia("PANEL_ROZJAZD_PROG_PCT", PROG_PCT)
    return {
        "wlaczony": alert_wlaczony(),
        "prog_pct": prog_pct,
        "prog": prog_pct / 100.0,
        "min_s": odczytaj_dodatnia("PANEL_ROZJAZD_MIN_S", MIN_S),
        "cooldown_s": odczytaj_dodatnia("PANEL_ROZJAZD_COOLDOWN_S", COOLDOWN_S),
    }


def reset_stan() -> None:
    with _lock:
        _stan["od"] = None
        _stan["ostatni_alert"] = None


def sciezka_rozjazdow(katalog: Path | None = None) -> Path:
    return (katalog or katalog_historia()) / "rozjazdy.csv"


def _ceny_swieze(ceny: dict, teraz: float) -> dict | None:
    from stanowisko import _do_sygnalu

    wynik = {}
    for nazwa in ZRODLA:
        zrodlo = ceny.get(nazwa) or {}
        swieza, _wiek = _do_sygnalu(zrodlo, teraz)
        if not swieza:
            return None
        wynik[nazwa] = float(zrodlo["cena"])
    return wynik


def krok(stan: dict, ceny: dict, teraz: float, konfig: dict) -> dict:
    """Czysty krok progu, czasu trwania i ciszy. Nie wysyła i nie zapisuje."""
    ostatni = stan.get("ostatni_alert")
    if not konfig.get("wlaczony"):
        return {"stan": {"od": None, "ostatni_alert": ostatni}, "alert": None}

    swieze = _ceny_swieze(ceny, teraz)
    if swieze is None:
        return {"stan": {"od": None, "ostatni_alert": ostatni}, "alert": None}

    mediana_cex = median((swieze["Binance"], swieze["OKX"], swieze["Kraken"]))
    if not math.isfinite(mediana_cex) or mediana_cex <= 0:
        return {"stan": {"od": None, "ostatni_alert": ostatni}, "alert": None}
    rozjazd = abs(swieze["Jupiter"] - mediana_cex) / mediana_cex
    if not math.isfinite(rozjazd) or rozjazd <= float(konfig["prog"]):
        return {"stan": {"od": None, "ostatni_alert": ostatni}, "alert": None}

    od = stan.get("od")
    if od is None:
        od = teraz
    trwanie = teraz - od
    alert = None
    if trwanie >= float(konfig["min_s"]):
        w_ciszy = ostatni is not None and (teraz - ostatni) < float(konfig["cooldown_s"])
        if not w_ciszy:
            ostatni = teraz
            alert = {
                "czas": datetime.now(timezone.utc),
                "jupiter": swieze["Jupiter"],
                "binance": swieze["Binance"],
                "okx": swieze["OKX"],
                "kraken": swieze["Kraken"],
                "mediana": float(mediana_cex),
                "rozjazd": float(rozjazd),
                "prog": float(konfig["prog"]),
                "trwanie_s": float(trwanie),
            }
    return {"stan": {"od": od, "ostatni_alert": ostatni}, "alert": alert}


def tekst_alertu(alert: dict) -> str:
    start = alert["czas"] - timedelta(seconds=float(alert["trwanie_s"]))
    procent = float(alert["rozjazd"]) * 100.0
    prog = float(alert["prog"]) * 100.0
    return (
        f"⚠️ MALY panel: rozjazd ceny SOL od {_fmt_warsaw(start)}, "
        f"Jupiter {alert['jupiter']:.4f}, mediana CEX {alert['mediana']:.4f}, "
        f"różnica {procent:.2f}%, próg {prog:.2f}%"
    )


def _liczba(wartosc: float) -> str:
    return format(float(wartosc), ".8f")


def dopisz_rozjazd(alert: dict, sciezka: Path | None = None) -> None:
    plik = sciezka or sciezka_rozjazdow()
    plik.parent.mkdir(parents=True, exist_ok=True)
    wiersz = {
        "czas_utc": alert["czas"].astimezone(timezone.utc).isoformat(timespec="seconds"),
        "jupiter": _liczba(alert["jupiter"]),
        "binance": _liczba(alert["binance"]),
        "okx": _liczba(alert["okx"]),
        "kraken": _liczba(alert["kraken"]),
        "mediana": _liczba(alert["mediana"]),
        "rozjazd": _liczba(alert["rozjazd"]),
        "prog": _liczba(alert["prog"]),
        "trwanie_s": format(float(alert["trwanie_s"]), ".3f"),
    }
    with _zapis_lock:
        nowy = not plik.exists() or plik.stat().st_size == 0
        with plik.open("a", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=POLA, lineterminator="\n")
            if nowy:
                writer.writeheader()
            writer.writerow(wiersz)


def _dostarcz(alert: dict, wyslij) -> None:
    try:
        dopisz_rozjazd(alert)
    except Exception:
        pass
    try:
        wyslij(tekst_alertu(alert))
    except Exception:
        pass


def _kopia_cache() -> dict:
    import stanowisko

    with stanowisko._lock:
        return {nazwa: dict(stanowisko._cache.get(nazwa) or {}) for nazwa in ZRODLA}


def po_porownaniu(teraz: float | None = None, wyslij=None) -> None:
    """Po cyklu cen. Przy wyłączonym alercie wraca od razu. Telegram idzie w tle."""
    if not alert_wlaczony():
        if _stan["od"] is not None:
            with _lock:
                _stan["od"] = None
        return
    try:
        konfig = wczytaj_konfiguracje()
    except ValueError:
        return
    moment = time.monotonic() if teraz is None else teraz
    ceny = _kopia_cache()
    with _lock:
        wynik = krok(dict(_stan), ceny, moment, konfig)
        _stan["od"] = wynik["stan"]["od"]
        _stan["ostatni_alert"] = wynik["stan"]["ostatni_alert"]
        alert = wynik["alert"]
    if alert is None:
        return
    nadawca = wyslij or _send_telegram
    watek = threading.Thread(
        target=_dostarcz,
        args=(alert, nadawca),
        name="rozjazd-telegram",
        daemon=True,
    )
    with _lock:
        _watki.append(watek)
    watek.start()


def zaczekaj(timeout: float = 2.0) -> None:
    with _lock:
        watki = list(_watki)
    for watek in watki:
        watek.join(timeout)
