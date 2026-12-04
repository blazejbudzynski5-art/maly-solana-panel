"""Odczyt dwóch pul SOL/USDC na żądanie.

Orca zostaje odniesieniem. Druga pula, Meteora, jest tą samą parą i jest
wyraźnie mniej aktywna: niższa płynność, niższy wolumen 24 h i mniej transakcji.
Oba adresy sprawdzone 2026-12-03 w CoinGecko on-chain
(`GET /onchain/networks/solana/pools/{address}`, `data.type` = `pool`).
Mint SOL i mint USDC są tokenami puli. Ten sam endpoint dla mintu SOL
zwraca HTTP 404, więc do ścieżki puli nie trafia adres tokena.

Pobranie idzie tylko z zakładki, z pamięcią podręczną 15 s. Awaria jednej puli
zostawia wynik drugiej. Nie wchodzi w takt stanowiska. Brak portfela i brak zleceń.
"""

from __future__ import annotations

import json
import math
import os
import ssl
import threading
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

from stanowisko import ATRYBUCJA_COINGECKO, baza_coingecko, naglowek_coingecko

PULA_SOL_USDC = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"
PULA_MNIEJ_AKTYWNA = "5rCf1DM8LjKTw4YqhnoLcngyZYeNnQqztScTogYHAS6"
SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SIEC = "solana"
PAMIEC_S = 15.0
TIMEOUT_S = 5.0
ATRYBUCJA = ATRYBUCJA_COINGECKO
PULE = (
    {"adres": PULA_SOL_USDC, "rola": "odniesienie", "etykieta": "Pula odniesienia"},
    {"adres": PULA_MNIEJ_AKTYWNA, "rola": "mniej_aktywna", "etykieta": "Pula mniej aktywna"},
)

_lock = threading.Lock()
_pamiec: dict = {"wynik": None, "do": 0.0}


def wyczysc_pamiec() -> None:
    with _lock:
        _pamiec["wynik"] = None
        _pamiec["do"] = 0.0


def _klucz() -> str:
    return os.environ.get("COINGECKO_API_KEY", "").strip()


def _bez_sekretu(tekst: str) -> str:
    sekret = _klucz()
    if not sekret:
        return tekst
    return tekst.replace(sekret, "[redacted]")


def url_puli(adres: str | None = None, baza: str | None = None) -> str:
    cel = adres or PULA_SOL_USDC
    if cel in (SOL_MINT, USDC_MINT):
        raise RuntimeError("adres puli nie może być adresem tokena")
    korzen = (baza or baza_coingecko()).rstrip("/")
    return (
        f"{korzen}/onchain/networks/{SIEC}/pools/{cel}"
        "?include=base_token,quote_token,dex"
    )


def _liczba_nieujemna(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        tekst = value.strip()
        if not tekst:
            return None
        value = tekst
    try:
        liczba = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(liczba) or liczba < 0:
        return None
    return liczba


def _calkowita_nieujemna(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        liczba = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        liczba = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        liczba = int(value.strip())
    else:
        return None
    if liczba < 0:
        return None
    return liczba


def _stan_transakcji(liczba: int | None) -> str:
    if liczba is None:
        return "brak"
    if liczba == 0:
        return "zero"
    return "liczba"


def _adres_tokenu(payload: dict, relacja: str) -> str | None:
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    relationships = data.get("relationships")
    if not isinstance(relationships, dict):
        return None
    wskazanie = relationships.get(relacja)
    if not isinstance(wskazanie, dict):
        return None
    rekord = wskazanie.get("data")
    if not isinstance(rekord, dict):
        return None
    ident = rekord.get("id")
    if not isinstance(ident, str) or not ident:
        return None
    included = payload.get("included")
    if not isinstance(included, list):
        return None
    for item in included:
        if not isinstance(item, dict) or item.get("type") != "token" or item.get("id") != ident:
            continue
        attributes = item.get("attributes")
        if not isinstance(attributes, dict):
            return None
        adres = attributes.get("address")
        if isinstance(adres, str) and adres:
            return adres
        return None
    return None


def _nazwa_dex(payload: dict) -> str | None:
    included = payload.get("included")
    if not isinstance(included, list):
        return None
    for item in included:
        if not isinstance(item, dict) or item.get("type") != "dex":
            continue
        attributes = item.get("attributes")
        if not isinstance(attributes, dict):
            return None
        nazwa = attributes.get("name")
        if isinstance(nazwa, str) and nazwa.strip():
            return nazwa.strip()
        return None
    return None


def _transakcje_24h(attributes: dict) -> int | None:
    transakcje = attributes.get("transactions")
    if not isinstance(transakcje, dict) or "h24" not in transakcje:
        return None
    h24 = transakcje.get("h24")
    if not isinstance(h24, dict) or "buys" not in h24 or "sells" not in h24:
        return None
    kupna = _calkowita_nieujemna(h24.get("buys"))
    sprzedaze = _calkowita_nieujemna(h24.get("sells"))
    if kupna is None or sprzedaze is None:
        return None
    return kupna + sprzedaze


def parsuj_pule(payload: dict, adres_puli: str | None = None) -> dict:
    """Wyciąga cenę SOL, płynność, wolumen i liczbę transakcji z odpowiedzi puli."""
    oczekiwany = adres_puli or PULA_SOL_USDC
    if not isinstance(payload, dict):
        raise ValueError("nie_pula")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("type") != "pool":
        raise ValueError("nie_pula")
    attributes = data.get("attributes")
    if not isinstance(attributes, dict):
        raise ValueError("nie_pula")
    adres = attributes.get("address")
    if adres != oczekiwany or adres in (SOL_MINT, USDC_MINT):
        raise ValueError("nie_pula")
    bazowy = _adres_tokenu(payload, "base_token")
    kwotowany = _adres_tokenu(payload, "quote_token")
    para = {bazowy, kwotowany}
    if para != {SOL_MINT, USDC_MINT}:
        raise ValueError("brak_pary")
    if bazowy == SOL_MINT:
        cena = _liczba_nieujemna(attributes.get("base_token_price_usd"))
    else:
        cena = _liczba_nieujemna(attributes.get("quote_token_price_usd"))
    wolumen = attributes.get("volume_usd")
    if isinstance(wolumen, dict) and "h24" in wolumen:
        wolumen_24h = _liczba_nieujemna(wolumen.get("h24"))
    else:
        wolumen_24h = None
    transakcje = _transakcje_24h(attributes)
    return {
        "dex": _nazwa_dex(payload),
        "cena_sol_usd": cena,
        "plynnosc_usd": _liczba_nieujemna(attributes.get("reserve_in_usd")),
        "wolumen_24h_usd": wolumen_24h,
        "transakcje_24h": transakcje,
        "transakcje_24h_stan": _stan_transakcji(transakcje),
    }


def _znacznik(czas: datetime) -> str:
    return czas.astimezone(timezone.utc).isoformat(timespec="seconds")


def _szkielet_puli(spec: dict, czas: datetime, blad: str, http: int | None = None) -> dict:
    return {
        "rola": spec["rola"],
        "etykieta": spec["etykieta"],
        "rodzaj": "pool",
        "adres_puli": spec["adres"],
        "siec": SIEC,
        "para": "SOL/USDC",
        "dex": None,
        "token_sol": SOL_MINT,
        "token_usdc": USDC_MINT,
        "cena_sol_usd": None,
        "plynnosc_usd": None,
        "wolumen_24h_usd": None,
        "transakcje_24h": None,
        "transakcje_24h_stan": "brak",
        "czas_pobrania_utc": _znacznik(czas),
        "blad": _bez_sekretu(blad),
        "http": http,
    }


def _podobna_cena(lewa, prawa) -> bool | None:
    if lewa is None or prawa is None:
        return None
    baza = max(abs(lewa), abs(prawa))
    if baza == 0:
        return True
    return abs(lewa - prawa) / baza <= 0.01


def _fragment_mniejszy(lewa, prawa, mniejszy: str, wiekszy: str, ten_sam: str, brak: str, zero: str) -> str:
    if lewa is None or prawa is None:
        return brak
    if lewa == 0 and prawa == 0:
        return zero
    if prawa < lewa:
        return mniejszy
    if prawa > lewa:
        return wiekszy
    return ten_sam


def wniosek(pierwsza: dict, druga: dict) -> str:
    """Krótki wniosek z liczb. Brak pola zostaje brakiem, zero zostaje zerem."""
    if pierwsza.get("blad") and druga.get("blad"):
        return "Brak liczb do porównania."
    if pierwsza.get("blad"):
        return "Pula Orca nie dała liczb. Druga pula zostaje na ekranie."
    if druga.get("blad"):
        return "Druga pula nie dała liczb. Pula Orca zostaje na ekranie."
    cena = _podobna_cena(pierwsza.get("cena_sol_usd"), druga.get("cena_sol_usd"))
    if cena is None:
        cena_tekst = "Brak ceny do porównania"
    elif cena:
        cena_tekst = "Podobna cena"
    else:
        cena_tekst = "Cena SOL różni się"
    plynnosc = _fragment_mniejszy(
        pierwsza.get("plynnosc_usd"),
        druga.get("plynnosc_usd"),
        "mniejsza płynność",
        "większa płynność",
        "ta sama płynność",
        "płynność: brak danych",
        "płynność: zero po obu stronach",
    )
    wolumen = _fragment_mniejszy(
        pierwsza.get("wolumen_24h_usd"),
        druga.get("wolumen_24h_usd"),
        "mniejszy wolumen 24 h",
        "większy wolumen 24 h",
        "ten sam wolumen 24 h",
        "wolumen 24 h: brak danych",
        "wolumen 24 h: zero po obu stronach",
    )
    if (
        pierwsza.get("transakcje_24h_stan") == "brak"
        or druga.get("transakcje_24h_stan") == "brak"
    ):
        transakcje = "transakcje 24 h: brak danych"
    elif druga.get("transakcje_24h_stan") == "zero" and pierwsza.get("transakcje_24h_stan") != "zero":
        transakcje = "zero transakcji w drugiej puli"
    else:
        transakcje = _fragment_mniejszy(
            pierwsza.get("transakcje_24h"),
            druga.get("transakcje_24h"),
            "mniej transakcji",
            "więcej transakcji",
            "tyle samo transakcji",
            "transakcje 24 h: brak danych",
            "obie pule mają zero transakcji",
        )
    if (
        cena_tekst == "Podobna cena"
        and plynnosc == "mniejsza płynność"
        and wolumen == "mniejszy wolumen 24 h"
        and transakcje == "mniej transakcji"
    ):
        return "Podobna cena, ale mniejsza płynność, mniejszy wolumen 24 h i mniej transakcji."
    return f"{cena_tekst}, {plynnosc}, {wolumen}, {transakcje}."


def _opakuj(pule: list[dict], czas: datetime, z_cache: bool = False) -> dict:
    tekst = wniosek(pule[0], pule[1]) if len(pule) >= 2 else "Brak liczb do porównania."
    return {
        "dry_run": True,
        "wyslano_on_chain": "nie",
        "atrybucja": ATRYBUCJA,
        "czas_pobrania_utc": _znacznik(czas),
        "z_cache": z_cache,
        "pamiec_s": PAMIEC_S,
        "wniosek": tekst,
        "pule": pule,
    }


def _pobierz_jedna(spec: dict, czas: datetime, otwieracz, naglowki: dict) -> dict:
    try:
        kod, tresc = otwieracz(url_puli(spec["adres"]), TIMEOUT_S, naglowki)
    except (URLError, TimeoutError, OSError):
        return _szkielet_puli(spec, czas, "błąd API")
    except Exception as exc:
        return _szkielet_puli(spec, czas, _bez_sekretu(f"błąd API: {exc}"))
    if not isinstance(kod, int):
        return _szkielet_puli(spec, czas, "błąd API")
    if kod != 200:
        return _szkielet_puli(spec, czas, f"błąd API (HTTP {kod})", http=kod)
    try:
        payload = json.loads(tresc.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, AttributeError):
        return _szkielet_puli(spec, czas, "błąd API", http=kod)
    try:
        sparsowane = parsuj_pule(payload, spec["adres"])
    except ValueError as exc:
        powod = str(exc)
        if powod == "brak_pary":
            return _szkielet_puli(spec, czas, "brak potwierdzenia pary SOL/USDC", http=kod)
        return _szkielet_puli(spec, czas, "odpowiedź nie jest pulą SOL/USDC", http=kod)
    wynik = _szkielet_puli(spec, czas, "")
    wynik.update(sparsowane)
    wynik["http"] = kod
    wynik["rodzaj"] = "pool"
    wynik["rola"] = spec["rola"]
    wynik["etykieta"] = spec["etykieta"]
    wynik["adres_puli"] = spec["adres"]
    return wynik


def _pobierz(czas: datetime, otwieracz) -> dict:
    if not _klucz():
        pule = [_szkielet_puli(spec, czas, "niedostępne") for spec in PULE]
        return _opakuj(pule, czas)
    naglowki = {naglowek_coingecko(): _klucz()}
    pule = [_pobierz_jedna(spec, czas, otwieracz, naglowki) for spec in PULE]
    return _opakuj(pule, czas)


def _kopia_odczytu(zapis: dict, z_cache: bool) -> dict:
    kopia = dict(zapis)
    kopia["pule"] = [dict(pula) for pula in zapis.get("pule") or []]
    kopia["z_cache"] = z_cache
    kopia["pamiec_s"] = PAMIEC_S
    return kopia


def _odczyt(*, teraz: float | None, czas: datetime | None, otwieracz) -> dict:
    moment = time.monotonic() if teraz is None else float(teraz)
    znacznik = czas if isinstance(czas, datetime) else datetime.now(timezone.utc)
    zapis = _pamiec.get("wynik")
    if isinstance(zapis, dict) and moment < float(_pamiec.get("do") or 0.0):
        return _kopia_odczytu(zapis, True)
    wynik = _pobierz(znacznik, otwieracz or _pobierz_siec)
    wynik["z_cache"] = False
    wynik["pamiec_s"] = PAMIEC_S
    if wynik.get("pule") and all(not pula.get("blad") for pula in wynik["pule"]):
        _pamiec["wynik"] = _kopia_odczytu(wynik, False)
        _pamiec["do"] = moment + PAMIEC_S
    return wynik


def odczyt(*, teraz: float | None = None, czas: datetime | None = None, otwieracz=None) -> dict:
    """Jedno pobranie albo świeży wpis z pamięci. Nie woła sieci przy braku klucza."""
    with _lock:
        return _odczyt(teraz=teraz, czas=czas, otwieracz=otwieracz)


def odczyt_pamieci() -> dict | None:
    """Kopia pamięci podręcznej pul. Bez HTTP, także gdy wpis jest stary."""
    with _lock:
        zapis = _pamiec.get("wynik")
        if not isinstance(zapis, dict):
            return None
        return _kopia_odczytu(zapis, True)


def _pobierz_siec(url: str, timeout: float, naglowki: dict) -> tuple[int, bytes]:
    zadanie = Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "User-Agent": "MalyPanel/1.0",
        },
    )
    for nazwa, wartosc in naglowki.items():
        if wartosc:
            zadanie.add_unredirected_header(str(nazwa), str(wartosc))
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(zadanie, timeout=timeout) as odpowiedz:
            kod = getattr(odpowiedz, "status", None) or odpowiedz.getcode()
            return int(kod), odpowiedz.read(1_000_000)
    except HTTPError as exc:
        tresc = exc.read(1_000_000) if exc.fp is not None else b""
        return int(exc.code), tresc
