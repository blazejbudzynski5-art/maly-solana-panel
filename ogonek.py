"""Zakładka Long Tail: skaner kontra on-chain CoinGecko.

Tokeny ze skanera dostają cenę DEX, GT Score, mint/freeze i rozkład
posiadaczy. Osobno lista trending pul Solany pokazuje ogon, którego
skaner jeszcze nie ma. Werdykt jest liczony w panelu — to nie jest
pole CoinGecko. DRY_RUN, bez portfela i bez zleceń.

Pobranie idzie na żądanie, z pamięcią 30 s, poza taktem stanowiska.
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

from stanowisko import (
    ATRYBUCJA_COINGECKO,
    SOL_MINT,
    baza_coingecko,
    monety_ze_skanera,
    naglowek_coingecko,
    snapshot,
)

SIEC = "solana"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
SOL_NATYWNY = "11111111111111111111111111111111"
STALE = frozenset({SOL_MINT, USDC_MINT, USDT_MINT, SOL_NATYWNY})
LIMIT_SKANERA = 4
LIMIT_TRENDING = 8
PAMIEC_S = 30.0
TIMEOUT_S = 8.0
PROG_GT = 50.0
PROG_TOP10 = 30.0
PROG_LUKI = 0.05
ATRYBUCJA = ATRYBUCJA_COINGECKO
OPIS_WERDYKTU = (
    "Werdykt panelu, nie pole CoinGecko. Data by Coingecko API."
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


def _liczba(value) -> float | None:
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
    if not math.isfinite(liczba):
        return None
    return liczba


def _liczba_nieujemna(value) -> float | None:
    liczba = _liczba(value)
    if liczba is None or liczba < 0:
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


def _znacznik(czas: datetime) -> str:
    return czas.astimezone(timezone.utc).isoformat(timespec="seconds")


def url_ceny(adresy: list[str], baza: str | None = None) -> str:
    if not adresy:
        raise RuntimeError("brak adresów tokenów")
    for adres in adresy:
        if not adres or "/" in adres or "?" in adres:
            raise RuntimeError("zły adres tokena")
    korzen = (baza or baza_coingecko()).rstrip("/")
    lista = ",".join(adresy)
    return (
        f"{korzen}/onchain/simple/networks/{SIEC}/token_price/{lista}"
        "?include_24hr_price_change=true&include_total_reserve_in_usd=true"
    )


def url_info(adres: str, baza: str | None = None) -> str:
    if not adres or "/" in adres or "?" in adres:
        raise RuntimeError("zły adres tokena")
    korzen = (baza or baza_coingecko()).rstrip("/")
    return f"{korzen}/onchain/networks/{SIEC}/tokens/{adres}/info"


def url_trending(baza: str | None = None) -> str:
    korzen = (baza or baza_coingecko()).rstrip("/")
    return (
        f"{korzen}/onchain/networks/{SIEC}/trending_pools"
        "?include=base_token,quote_token,dex"
    )


def _wartosc_mapy(mapa, mint: str):
    if not isinstance(mapa, dict):
        return None
    if mint in mapa:
        return mapa[mint]
    for klucz, wartosc in mapa.items():
        if str(klucz) == mint:
            return wartosc
    return None


def parsuj_ceny(payload: dict, minty: list[str]) -> dict[str, dict]:
    if not isinstance(payload, dict):
        raise ValueError("nie_cena")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("type") not in (
        None,
        "simple_token_price",
    ):
        raise ValueError("nie_cena")
    attributes = data.get("attributes")
    if not isinstance(attributes, dict):
        raise ValueError("nie_cena")
    wynik = {}
    for mint in minty:
        cena = _liczba_nieujemna(_wartosc_mapy(attributes.get("token_prices"), mint))
        if cena is None:
            continue
        wynik[mint] = {
            "cena_usd": cena,
            "zmiana_24h": _liczba(
                _wartosc_mapy(attributes.get("h24_price_change_percentage"), mint)
            ),
            "plynnosc_usd": _liczba_nieujemna(
                _wartosc_mapy(attributes.get("total_reserve_in_usd"), mint)
            ),
        }
    if not wynik:
        raise ValueError("nie_cena")
    return wynik


def _uprawnienie_aktywne(value) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        tekst = value.strip().lower()
        if not tekst or tekst in {"unknown", "null", "none"}:
            return None
        if tekst in {"no", "false", "0"}:
            return False
        if tekst in {"yes", "true", "1"}:
            return True
        return True
    return None


def _honeypot(value) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        tekst = value.strip().lower()
        if tekst in {"unknown", "", "null", "none"}:
            return None
        if tekst in {"yes", "true", "1"}:
            return True
        if tekst in {"no", "false", "0"}:
            return False
        return None
    return None


def parsuj_info(payload: dict, mint: str) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("nie_info")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("type") != "token":
        raise ValueError("nie_info")
    attributes = data.get("attributes")
    if not isinstance(attributes, dict):
        raise ValueError("nie_info")
    adres = attributes.get("address")
    if adres != mint:
        raise ValueError("nie_info")
    holders = attributes.get("holders")
    if not isinstance(holders, dict):
        holders = {}
    rozklad = holders.get("distribution_percentage")
    if not isinstance(rozklad, dict):
        rozklad = {}
    top10 = _liczba_nieujemna(rozklad.get("top_10"))
    return {
        "nazwa": attributes.get("name") or mint,
        "symbol": attributes.get("symbol") or "",
        "gt_score": _liczba_nieujemna(attributes.get("gt_score")),
        "gt_verified": bool(attributes.get("gt_verified")),
        "mint_authority": attributes.get("mint_authority"),
        "freeze_authority": attributes.get("freeze_authority"),
        "mint_aktywny": _uprawnienie_aktywne(attributes.get("mint_authority")),
        "freeze_aktywny": _uprawnienie_aktywne(attributes.get("freeze_authority")),
        "honeypot": _honeypot(attributes.get("is_honeypot")),
        "posiadacze": _calkowita_nieujemna(holders.get("count")),
        "top10_pct": top10,
    }


def _included_mapa(payload: dict, typ: str) -> dict:
    included = payload.get("included")
    if not isinstance(included, list):
        return {}
    mapa = {}
    for item in included:
        if not isinstance(item, dict) or item.get("type") != typ:
            continue
        ident = item.get("id")
        attributes = item.get("attributes")
        if isinstance(ident, str) and isinstance(attributes, dict):
            mapa[ident] = attributes
    return mapa


def _relacja_id(pool: dict, nazwa: str) -> str | None:
    relationships = pool.get("relationships")
    if not isinstance(relationships, dict):
        return None
    wskazanie = relationships.get(nazwa)
    if not isinstance(wskazanie, dict):
        return None
    rekord = wskazanie.get("data")
    if not isinstance(rekord, dict):
        return None
    ident = rekord.get("id")
    return ident if isinstance(ident, str) else None


def _token_ogona(base_id, quote_id, tokeny: dict) -> dict | None:
    kandydaci = []
    for ident in (base_id, quote_id):
        attributes = tokeny.get(ident) or {}
        adres = attributes.get("address")
        if isinstance(adres, str) and adres and adres not in STALE:
            kandydaci.append(attributes)
    if len(kandydaci) != 1:
        return None
    return kandydaci[0]


def _adres_relacji(ident, tokeny: dict) -> str | None:
    attributes = tokeny.get(ident) or {}
    adres = attributes.get("address")
    return adres if isinstance(adres, str) and adres else None


def _cena_ogona(attributes: dict, ogon: dict, base_id, quote_id, tokeny: dict):
    """Cena strony tokena ogona: base albo quote, nie zawsze base_token_price_usd."""
    mint = ogon.get("address")
    if mint == _adres_relacji(quote_id, tokeny):
        return _liczba_nieujemna(attributes.get("quote_token_price_usd"))
    if mint == _adres_relacji(base_id, tokeny):
        return _liczba_nieujemna(attributes.get("base_token_price_usd"))
    return None


def parsuj_trending(payload: dict, minty_skanera: set[str]) -> list[dict]:
    if not isinstance(payload, dict):
        raise ValueError("nie_trending")
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("nie_trending")
    tokeny = _included_mapa(payload, "token")
    dexy = _included_mapa(payload, "dex")
    wynik = []
    widziane = set()
    for pool in data:
        if not isinstance(pool, dict) or pool.get("type") != "pool":
            continue
        attributes = pool.get("attributes")
        if not isinstance(attributes, dict):
            continue
        adres_puli = attributes.get("address")
        if not isinstance(adres_puli, str) or not adres_puli:
            continue
        base_id = _relacja_id(pool, "base_token")
        quote_id = _relacja_id(pool, "quote_token")
        ogon = _token_ogona(base_id, quote_id, tokeny)
        if not ogon:
            continue
        mint = ogon.get("address")
        if mint in widziane:
            continue
        widziane.add(mint)
        dex_id = _relacja_id(pool, "dex")
        dex = (dexy.get(dex_id) or {}).get("name") if dex_id else None
        wynik.append({
            "para": attributes.get("name") or "",
            "adres_puli": adres_puli,
            "dex": dex,
            "mint": mint,
            "nazwa": ogon.get("name") or mint,
            "symbol": ogon.get("symbol") or "",
            "cena_usd": _cena_ogona(attributes, ogon, base_id, quote_id, tokeny),
            "plynnosc_usd": _liczba_nieujemna(attributes.get("reserve_in_usd")),
            "wolumen_24h_usd": _liczba_nieujemna(
                (attributes.get("volume_usd") or {}).get("h24")
                if isinstance(attributes.get("volume_usd"), dict)
                else None
            ),
            "w_skanerze": mint in minty_skanera,
        })
        if len(wynik) >= LIMIT_TRENDING:
            break
    return wynik


def _luka(skaner, onchain) -> float | None:
    if skaner is None or onchain is None:
        return None
    baza = max(abs(skaner), abs(onchain))
    if baza == 0:
        return 0.0
    return (skaner - onchain) / baza


def werdykt(info: dict, *, bazowy: bool) -> dict:
    """Werdykt panelu. Nie jest polem CoinGecko."""
    powody = []
    if bazowy:
        if info.get("mint_aktywny") is False and info.get("freeze_aktywny") is False:
            return {
                "werdykt": "BAZOWY",
                "powody": ["SOL: mint i freeze zamknięte w Token Info."],
                "zrodlo_werdyktu": "panel",
            }
        return {
            "werdykt": "BAZOWY",
            "powody": ["SOL zostaje odniesieniem, bez oceny ogona."],
            "zrodlo_werdyktu": "panel",
        }
    if info.get("honeypot") is True:
        powody.append("CoinGecko oznacza honeypot")
    if info.get("mint_aktywny") is True:
        powody.append("aktywne uprawnienie mint")
    if info.get("freeze_aktywny") is True:
        powody.append("aktywne uprawnienie freeze")
    if powody:
        return {"werdykt": "BLOKADA", "powody": powody, "zrodlo_werdyktu": "panel"}
    gt = info.get("gt_score")
    top10 = info.get("top10_pct")
    if gt is not None and gt < PROG_GT:
        powody.append(f"GT Score {gt:.1f} poniżej {PROG_GT:.0f}")
    if top10 is not None and top10 >= PROG_TOP10:
        powody.append(f"top 10 posiadaczy {top10:.1f}%")
    if powody:
        return {"werdykt": "UWAGA", "powody": powody, "zrodlo_werdyktu": "panel"}
    braki = []
    if info.get("mint_aktywny") is None:
        braki.append("brak mint")
    if info.get("freeze_aktywny") is None:
        braki.append("brak freeze")
    if info.get("honeypot") is None:
        braki.append("brak honeypot")
    if info.get("posiadacze") is None:
        braki.append("brak liczby posiadaczy")
    if top10 is None:
        braki.append("brak udziału top 10")
    if gt is None:
        braki.append("brak GT Score")
    if braki:
        return {
            "werdykt": "NIEZNANY",
            "powody": braki,
            "zrodlo_werdyktu": "panel",
        }
    return {
        "werdykt": "CZYSTO",
        "powody": ["mint i freeze nieaktywne, honeypot nie, GT Score i koncentracja bez ostrzeżeń"],
        "zrodlo_werdyktu": "panel",
    }


def porownaj_shield(info: dict, shield: dict | None) -> str:
    if not shield:
        return "brak Shield"
    emisja = shield.get("emisja")
    freeze = shield.get("freeze")
    mint_cg = info.get("mint_aktywny")
    freeze_cg = info.get("freeze_aktywny")
    pary = []
    if mint_cg is None or emisja in (None, "nie sprawdzono"):
        pary.append(None)
    else:
        pary.append((mint_cg is True) == (emisja == "otwarta"))
    if freeze_cg is None or freeze in (None, "nie sprawdzono"):
        pary.append(None)
    else:
        pary.append((freeze_cg is True) == (freeze == "aktywny"))
    if all(item is None for item in pary):
        return "brak porównania"
    if any(item is False for item in pary):
        return "rozbieżne"
    if any(item is True for item in pary):
        return "zgodne"
    return "brak porównania"


def wniosek(tokeny: list[dict], trending: list[dict]) -> str:
    if not tokeny and not trending:
        return "Brak liczb do porównania."
    uwagi = [t for t in tokeny if t.get("werdykt") in ("UWAGA", "BLOKADA")]
    poza = [t for t in trending if not t.get("w_skanerze")]
    if tokeny and all(t.get("blad") for t in tokeny) and not trending:
        return "Brak liczb do porównania."
    czesci = []
    if uwagi:
        czesci.append(
            f"{len(uwagi)} token skanera ma werdykt panelu UWAGA albo BLOKADA"
            if len(uwagi) == 1
            else f"{len(uwagi)} tokeny skanera mają werdykt panelu UWAGA albo BLOKADA"
        )
    elif tokeny and any(not t.get("blad") for t in tokeny):
        czesci.append("Skaner zgadza się z Token Info albo brak ostrzeżeń panelu")
    if poza:
        czesci.append(
            f"{len(poza)} trending pul Solany nie ma w skanerze"
        )
    elif trending:
        czesci.append("Trending pule Solany są już w skanerze")
    if not czesci:
        return "Brak liczb do porównania."
    return ". ".join(czesci) + "."


def _szkielet_tokena(spec: dict, czas: datetime, blad: str) -> dict:
    return {
        "rola": spec.get("rola") or "skaner",
        "nazwa": spec.get("nazwa") or spec.get("mint") or "?",
        "symbol": spec.get("symbol") or "",
        "mint": spec.get("mint") or "",
        "bazowy": bool(spec.get("bazowy")),
        "cena_skaner_usd": spec.get("cena_usd"),
        "cena_onchain_usd": None,
        "luka": None,
        "zmiana_24h": None,
        "plynnosc_usd": spec.get("plynnosc_usd"),
        "gt_score": None,
        "gt_verified": None,
        "mint_authority": None,
        "freeze_authority": None,
        "posiadacze": None,
        "top10_pct": None,
        "werdykt": "NIEZNANY",
        "powody": [],
        "zrodlo_werdyktu": "panel",
        "porownanie_shield": "brak Shield",
        "czas_pobrania_utc": _znacznik(czas),
        "blad": _bez_sekretu(blad),
        "atrybucja": ATRYBUCJA,
    }


def _monety_skanera(monety) -> list:
    if monety is None:
        return list(monety_ze_skanera() or [])
    return list(monety)


def _minty_skanera(monety) -> set[str]:
    """Pełna lista mintów skanera, bez limitu pobieranych tokenów."""
    widziane = {SOL_MINT}
    for item in _monety_skanera(monety):
        mint = (item.get("mint") or "").strip()
        if mint:
            widziane.add(mint)
    return widziane


def _lista_skanera(monety) -> list[dict]:
    wynik = [{
        "rola": "odniesienie",
        "nazwa": "SOL",
        "symbol": "SOL",
        "mint": SOL_MINT,
        "bazowy": True,
        "cena_usd": None,
        "plynnosc_usd": None,
    }]
    widziane = {SOL_MINT}
    for item in _monety_skanera(monety):
        mint = (item.get("mint") or "").strip()
        if not mint or mint in widziane:
            continue
        widziane.add(mint)
        wynik.append({
            "rola": "skaner",
            "nazwa": item.get("nazwa") or mint,
            "symbol": item.get("symbol") or "",
            "mint": mint,
            "bazowy": False,
            "cena_usd": _liczba_nieujemna(item.get("cena_usd")),
            "plynnosc_usd": _liczba_nieujemna(item.get("plynnosc_usd")),
        })
        if len(wynik) >= LIMIT_SKANERA + 1:
            break
    return wynik


def _shield_dla(mint: str, shield_mapa: dict | None) -> dict | None:
    if isinstance(shield_mapa, dict) and mint in shield_mapa:
        wpis = shield_mapa.get(mint)
        return wpis if isinstance(wpis, dict) else None
    if shield_mapa is not None:
        return None
    try:
        for moneta in snapshot().get("monety") or []:
            if moneta.get("mint") == mint and isinstance(moneta.get("shield"), dict):
                return moneta["shield"]
    except Exception:
        return None
    return None


def _pobierz_json(url: str, timeout: float, naglowki: dict, otwieracz):
    kod, tresc = otwieracz(url, timeout, naglowki)
    if kod != 200:
        raise RuntimeError(f"HTTP {kod}")
    return json.loads(tresc.decode("utf-8"))


def _pobierz(czas: datetime, otwieracz, monety, shield_mapa) -> dict:
    specy = _lista_skanera(monety)
    if not _klucz():
        tokeny = [_szkielet_tokena(spec, czas, "niedostępne") for spec in specy]
        return _opakuj(tokeny, [], czas)
    naglowki = {naglowek_coingecko(): _klucz()}
    minty = [spec["mint"] for spec in specy if spec.get("mint")]
    ceny: dict[str, dict] = {}
    try:
        payload_cen = _pobierz_json(url_ceny(minty), TIMEOUT_S, naglowki, otwieracz)
        ceny = parsuj_ceny(payload_cen, minty)
    except Exception as exc:
        blad_cen = _bez_sekretu(f"błąd ceny: {exc}")
    else:
        blad_cen = ""
    tokeny = []
    for spec in specy:
        if blad_cen and spec["mint"] not in ceny:
            tokeny.append(_szkielet_tokena(spec, czas, blad_cen or "błąd API"))
            continue
        try:
            payload_info = _pobierz_json(
                url_info(spec["mint"]), TIMEOUT_S, naglowki, otwieracz
            )
            info = parsuj_info(payload_info, spec["mint"])
        except Exception as exc:
            tokeny.append(_szkielet_tokena(spec, czas, _bez_sekretu(f"błąd API: {exc}")))
            continue
        wiersz = _szkielet_tokena(spec, czas, "")
        wiersz.update(info)
        onchain = ceny.get(spec["mint"]) or {}
        wiersz["cena_onchain_usd"] = onchain.get("cena_usd")
        wiersz["zmiana_24h"] = onchain.get("zmiana_24h")
        if onchain.get("plynnosc_usd") is not None:
            wiersz["plynnosc_usd"] = onchain.get("plynnosc_usd")
        wiersz["luka"] = _luka(spec.get("cena_usd"), onchain.get("cena_usd"))
        ocena = werdykt(info, bazowy=bool(spec.get("bazowy")))
        if (
            not spec.get("bazowy")
            and wiersz["luka"] is not None
            and abs(wiersz["luka"]) >= PROG_LUKI
            and ocena["werdykt"] == "CZYSTO"
        ):
            ocena = {
                "werdykt": "UWAGA",
                "powody": [f"luka ceny skanera wobec DEX {wiersz['luka'] * 100:.1f}%"],
                "zrodlo_werdyktu": "panel",
            }
        wiersz.update(ocena)
        wiersz["porownanie_shield"] = porownaj_shield(
            info, _shield_dla(spec["mint"], shield_mapa)
        )
        tokeny.append(wiersz)
    trending = []
    try:
        payload_tr = _pobierz_json(url_trending(), TIMEOUT_S, naglowki, otwieracz)
        trending = parsuj_trending(payload_tr, _minty_skanera(monety))
    except Exception:
        trending = []
    return _opakuj(tokeny, trending, czas)


def _opakuj(tokeny: list[dict], trending: list[dict], czas: datetime) -> dict:
    return {
        "dry_run": True,
        "wyslano_on_chain": "nie",
        "atrybucja": ATRYBUCJA,
        "opis_werdyktu": OPIS_WERDYKTU,
        "czas_pobrania_utc": _znacznik(czas),
        "z_cache": False,
        "pamiec_s": PAMIEC_S,
        "wniosek": wniosek(tokeny, trending),
        "tokeny": tokeny,
        "trending": trending,
    }


def _kopia(zapis: dict, z_cache: bool) -> dict:
    kopia = dict(zapis)
    kopia["tokeny"] = [dict(item) for item in zapis.get("tokeny") or []]
    kopia["trending"] = [dict(item) for item in zapis.get("trending") or []]
    kopia["z_cache"] = z_cache
    kopia["pamiec_s"] = PAMIEC_S
    return kopia


def odczyt(
    *,
    teraz: float | None = None,
    czas: datetime | None = None,
    otwieracz=None,
    monety=None,
    shield=None,
) -> dict:
    """Jedno pobranie albo świeży wpis z pamięci. Nie woła sieci przy braku klucza."""
    with _lock:
        moment = time.monotonic() if teraz is None else float(teraz)
        znacznik = czas if isinstance(czas, datetime) else datetime.now(timezone.utc)
        zapis = _pamiec.get("wynik")
        if isinstance(zapis, dict) and moment < float(_pamiec.get("do") or 0.0):
            return _kopia(zapis, True)
        wynik = _pobierz(
            znacznik,
            otwieracz or _pobierz_siec,
            monety,
            shield,
        )
        if wynik.get("tokeny") and all(not t.get("blad") for t in wynik["tokeny"]):
            _pamiec["wynik"] = _kopia(wynik, False)
            _pamiec["do"] = moment + PAMIEC_S
        return wynik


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
    except URLError as exc:
        raise TimeoutError(str(exc.reason) if getattr(exc, "reason", None) else str(exc))
