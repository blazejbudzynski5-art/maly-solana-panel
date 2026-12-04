"""Strategy Researcher: badanie historii, bez zleceń i bez sterowania Sniperem.

Rozdziela dwa osobne pytania:
- formacje na zamkniętych świecach Kraken SOL/USD 5 min;
- ocenę obecnej strategii luk między Jupiterem a giełdami.

Świece Krakena nie są testem strategii luk. Do luki potrzebna jest historia
zsynchronizowanych kwotowań Jupiter, Binance, OKX i Kraken. Brak tej historii
jest raportowany wprost, bez uzupełniania.

Pierwsza wersja bada formacje Quant Candle (doji, młot, objęcie wzrostowe
i spadkowe) oraz dodatkowe oznaczenia (star, inside, outside) na już
pobranych zamkniętych świecach, tymi samymi regułami. Oznaczenia są
dodatkowe i mogą współistnieć z formacją główną. Każdą obserwację liczymy
najwyżej raz w obrębie danego oznaczenia. Rozpoznawanie używa wyłącznie
danych znanych w chwili zamknięcia badanej świecy. Późniejsze ceny służą
tylko do oceny brutto zmiany ceny po 1, 3 i 6 świecach (5, 15 i 30 min).
Niekompletny horyzont nie jest zerem ani stratą. Konfliktów i luk czasu
nie uzupełniamy.

Wynik to zmiana ceny brutto, nie zysk portfela i nie wynik transakcji.
Poniżej 20 obserwacji jest mała próba. Moduł nie ogłasza najlepszej strategii.
Nie składa zleceń, nie zmienia parametrów i nie woła HTTP.
"""

from __future__ import annotations

from datetime import datetime, timezone
from statistics import mean, median

import quant_candle

HORYZONTY_SWIEC = (1, 3, 6)
PROG_MALEJ_PROBY = 20
FORMACJE = (
    quant_candle.FORMACJA_DOJI,
    quant_candle.FORMACJA_MLOT,
    quant_candle.FORMACJA_OBJECIE_WZROSTOWE,
    quant_candle.FORMACJA_OBJECIE_SPADKOWE,
)
OZNACZENIA = quant_candle.OZNACZENIA
ETYKIETY_FORMACJI = {
    quant_candle.FORMACJA_DOJI: "doji",
    quant_candle.FORMACJA_MLOT: "młot",
    quant_candle.FORMACJA_OBJECIE_WZROSTOWE: "objęcie wzrostowe",
    quant_candle.FORMACJA_OBJECIE_SPADKOWE: "objęcie spadkowe",
}
ETYKIETY_OZNACZEN = {
    quant_candle.OZNACZENIE_STAR: "star",
    quant_candle.OZNACZENIE_INSIDE: "inside",
    quant_candle.OZNACZENIE_OUTSIDE: "outside",
}
ZRODLA_LUKI = ("Jupiter", "Binance", "OKX", "Kraken")
OSTRZEZENIE_WYNIKU = (
    "To zmiana ceny brutto, nie zysk portfela ani wynik wykonanych transakcji. "
    "Formacja nie jest gwarancją ruchu ceny ani zgodą na handel. "
    "Nie ogłaszam najlepszej strategii."
)
OGRANICZENIA = (
    "Badanie formacji korzysta wyłącznie z zamkniętych świec Kraken SOL/USD 5 min.",
    "Świece Krakena nie są testem strategii luk między Jupiterem a giełdami.",
    "Do strategii luk potrzebna jest historia zsynchronizowanych kwotowań "
    "Jupiter, Binance, OKX i Kraken z tego samego momentu.",
    "Rozpoznawanie formacji nie używa przyszłych świec.",
    "Niekompletny horyzont nie jest liczony jako zero ani strata.",
    "Luk czasu i sprzecznych duplikatów nie uzupełniamy.",
    "Wynik to zmiana ceny brutto, nie zysk portfela.",
    "Poniżej 20 zakończonych obserwacji oznaczam małą próbę.",
    "Star, inside i outside są oznaczeniami dodatkowymi i mogą współistnieć "
    "z doji, młotem albo objęciem. Ta sama świeca może więc wejść do więcej "
    "niż jednego zestawu. W obrębie danego oznaczenia każdą obserwację liczę "
    "najwyżej raz.",
    "Star to geometria świecy z długim górnym knotem. Sam kształt nie "
    "potwierdza odwrócenia trendu.",
    "Inside i outside wymagają poprzedniej poprawnej zamkniętej świecy "
    "oddalonej dokładnie o 5 min. Luka czasu albo brak poprzedniej świecy "
    "wyklucza te oznaczenia.",
    "Nie ogłaszam najlepszej strategii na podstawie tych statystyk.",
    "DRY_RUN. WYSLANO_ON_CHAIN=nie. Bez zleceń i bez sterowania Sniperem.",
)
NAKLADANIE = (
    "Formacja główna (doji, młot, objęcie) i oznaczenia dodatkowe (star, inside, "
    "outside) mogą się nakładać na tej samej świecy. Wyniki nie są rozłączne: "
    "świeca liczona jako doji może jednocześnie wejść do star albo inside. "
    "W obrębie jednego oznaczenia ta sama obserwacja liczy się najwyżej raz."
)
BRAK_HISTORII_LUK = (
    "brak historii zsynchronizowanych kwotowań Jupiter, Binance, OKX i Kraken"
)


def _utc_teraz() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def minuty_horyzontu(horyzont: int, interwal_min: int = quant_candle.INTERWAL_SWIECY_MIN) -> int:
    return int(horyzont) * int(interwal_min)


def rozpoznaj_w_chwili(swiece: list[dict], indeks: int, interwal_s: int = quant_candle.INTERWAL_SWIECY_S) -> dict:
    """Formacja w chwili zamknięcia świecy indeks. Prefiks 0..indeks, bez przyszłości."""
    if indeks < 0 or indeks >= len(swiece):
        return {
            "formacja": None,
            "uzasadnienie": "Brak świecy w tej chwili. " + quant_candle.OSTRZEZENIE_FORMACJI,
            "ciagle": False,
        }
    return quant_candle.rozpoznaj_formacje(swiece[: indeks + 1], interwal_s)


def horyzont_kompletny(
    swiece: list[dict],
    indeks: int,
    horyzont: int,
    interwal_s: int = quant_candle.INTERWAL_SWIECY_S,
) -> bool:
    """True tylko gdy wszystkie świece od indeks do indeks+horyzont istnieją, są poprawne i ciągłe."""
    if horyzont <= 0 or indeks < 0:
        return False
    koniec = indeks + horyzont
    if koniec >= len(swiece):
        return False
    for krok in range(indeks, koniec):
        biezaca = swiece[krok]
        nastepna = swiece[krok + 1]
        if not isinstance(biezaca, dict) or not isinstance(nastepna, dict):
            return False
        if biezaca.get("close") is None or nastepna.get("close") is None:
            return False
        if nastepna.get("czas") is None or biezaca.get("czas") is None:
            return False
        if nastepna["czas"] - biezaca["czas"] != interwal_s:
            return False
    return True


def zmiana_ceny(start: dict, koniec: dict) -> float | None:
    """Relatywna zmiana close. Brak albo niedodatnia cena startu to brak, nie zero."""
    try:
        c0 = float(start["close"])
        c1 = float(koniec["close"])
    except (TypeError, ValueError, KeyError):
        return None
    if not (c0 > 0) or c1 <= 0:
        return None
    return (c1 - c0) / c0


def _kierunek(zmiana: float) -> str:
    if zmiana > 0:
        return "wzrost"
    if zmiana < 0:
        return "spadek"
    return "brak_zmiany"


def statystyki_zmian(zmiany: list[float]) -> dict:
    """Udziały i średnie. Pusta lista to brak (None), nie zero zmiany."""
    n = len(zmiany)
    if n == 0:
        return {
            "obserwacje": 0,
            "wzrosty": 0,
            "spadki": 0,
            "brak_zmiany": 0,
            "udzial_wzrostow": None,
            "udzial_spadkow": None,
            "udzial_bez_zmiany": None,
            "srednia": None,
            "mediana": None,
            "mala_proba": True,
        }
    wzrosty = sum(1 for item in zmiany if item > 0)
    spadki = sum(1 for item in zmiany if item < 0)
    bez = sum(1 for item in zmiany if item == 0)
    return {
        "obserwacje": n,
        "wzrosty": wzrosty,
        "spadki": spadki,
        "brak_zmiany": bez,
        "udzial_wzrostow": wzrosty / n,
        "udzial_spadkow": spadki / n,
        "udzial_bez_zmiany": bez / n,
        "srednia": mean(zmiany),
        "mediana": median(zmiany),
        "mala_proba": n < PROG_MALEJ_PROBY,
    }


def _porownanie(formacja: dict, baza: dict) -> dict:
    srednia_f = formacja.get("srednia")
    srednia_b = baza.get("srednia")
    mediana_f = formacja.get("mediana")
    mediana_b = baza.get("mediana")
    return {
        "srednia_formacji": srednia_f,
        "srednia_bazy": srednia_b,
        "mediana_formacji": mediana_f,
        "mediana_bazy": mediana_b,
        "roznica_srednich": None if srednia_f is None or srednia_b is None else srednia_f - srednia_b,
        "roznica_median": None if mediana_f is None or mediana_b is None else mediana_f - mediana_b,
        "obserwacje_formacji": formacja.get("obserwacje") or 0,
        "obserwacje_bazy": baza.get("obserwacje") or 0,
    }


def inwentaryzacja_danych(
    swiece: list[dict] | None,
    *,
    kwotowania_zsynchronizowane=None,
    ticker_ostatnie=None,
    diagnostyka_prob=None,
) -> dict:
    """Rozdziela dostępność świec formacji i historii luk. Nic nie uzupełnia."""
    zamkniete = [item for item in (swiece or []) if isinstance(item, dict)]
    poczatek = zamkniete[0] if zamkniete else None
    koniec = zamkniete[-1] if zamkniete else None
    formacje = {
        "dostepne": bool(zamkniete),
        "zrodlo": quant_candle.ZRODLO,
        "zrodlo_opis": quant_candle.ZRODLO_OPIS,
        "para": quant_candle.PARA,
        "interwal": f"{quant_candle.INTERWAL_SWIECY_MIN} min",
        "poczatek_utc": None if poczatek is None else poczatek.get("czas_utc"),
        "koniec_utc": None if koniec is None else koniec.get("czas_zamkniecia_utc"),
        "liczba_swiec": len(zamkniete),
        "to_nie_jest_test_luk": True,
        "uwaga": (
            "Zamknięte świece Kraken SOL/USD 5 min służą wyłącznie badaniu formacji. "
            "Samych świec Krakena nie przedstawiam jako testu strategii luk."
        ),
    }
    if not zamkniete:
        formacje["powod"] = "brak zamkniętych świec Kraken SOL/USD 5 min"

    szereg = list(kwotowania_zsynchronizowane or [])
    ticker = ticker_ostatnie if isinstance(ticker_ostatnie, dict) else {}
    diagnostyka = list(diagnostyka_prob or [])
    braki: list[str] = []
    if not szereg:
        braki.append(BRAK_HISTORII_LUK)
    ticker_ma_szereg = any(
        isinstance(ticker.get(nazwa), list) and len(ticker.get(nazwa) or []) > 1
        for nazwa in ZRODLA_LUKI
    )
    if ticker and not ticker_ma_szereg:
        braki.append(
            "cache tickera trzyma najwyżej bieżące kwotowanie każdego źródła, bez szeregu czasowego"
        )
    ceny_w_diagnostyce = any(
        isinstance(item, dict) and item.get("cena") is not None for item in diagnostyka
    )
    if diagnostyka and not ceny_w_diagnostyce:
        braki.append(
            "diagnostyka pobrania to próby HTTP per źródło (bez cen), nie zsynchronizowany snapshot czterech kwotowań"
        )
    if zamkniete:
        braki.append(
            "świece OHLC Krakena nie zastępują zsynchronizowanych kwotowań Jupiter, Binance, OKX i Kraken"
        )
    luka = {
        "dostepne": bool(szereg),
        "wymagane_zrodla": list(ZRODLA_LUKI),
        "powod": BRAK_HISTORII_LUK if not szereg else "",
        "braki": braki,
        "ticker_ostatnie": bool(ticker),
        "diagnostyka_prob": len(diagnostyka),
        "to_nie_sa_swiece_krakena": True,
    }
    return {
        "formacje_swiece": formacje,
        "strategia_luk": luka,
    }


def _baza_widoku(czas_analizy_utc: str | None = None) -> dict:
    return {
        "status": quant_candle.STATUS_BRAK,
        "powod": "",
        "zrodlo": quant_candle.ZRODLO,
        "zrodlo_opis": quant_candle.ZRODLO_OPIS,
        "para": quant_candle.PARA,
        "para_api": quant_candle.PARA_API,
        "interwal": f"{quant_candle.INTERWAL_SWIECY_MIN} min",
        "interwal_s": quant_candle.INTERWAL_SWIECY_S,
        "poczatek_utc": None,
        "koniec_utc": None,
        "liczba_swiec": 0,
        "czas_analizy_utc": czas_analizy_utc or _utc_teraz(),
        "ograniczenia": list(OGRANICZENIA),
        "horyzonty": [
            {"swiece": horyzont, "minuty": minuty_horyzontu(horyzont)}
            for horyzont in HORYZONTY_SWIEC
        ],
        "formacje": {},
        "oznaczenia": {},
        "nakladanie": NAKLADANIE,
        "baza": {},
        "inwentaryzacja": {},
        "nie_jest_sygnalem": True,
        "nie_steruje_sniperem": True,
        "wyslano_on_chain": "nie",
        "dry_run": True,
        "najlepsza_strategia": None,
        "to_nie_jest_test_luk": True,
    }


def widok_braku(powod: str, czas_analizy_utc: str | None = None, inwentaryzacja: dict | None = None) -> dict:
    widok = _baza_widoku(czas_analizy_utc)
    widok["status"] = quant_candle.STATUS_BRAK
    widok["powod"] = powod or "brak zamkniętych świec do badania"
    widok["inwentaryzacja"] = inwentaryzacja or inwentaryzacja_danych([])
    return widok


def widok_bledu(powod: str, czas_analizy_utc: str | None = None, inwentaryzacja: dict | None = None) -> dict:
    widok = _baza_widoku(czas_analizy_utc)
    widok["status"] = quant_candle.STATUS_BLAD
    widok["powod"] = powod or "błąd danych świec"
    widok["inwentaryzacja"] = inwentaryzacja or inwentaryzacja_danych([])
    return widok


def widok_blednych(powod: str, czas_analizy_utc: str | None = None, inwentaryzacja: dict | None = None) -> dict:
    widok = _baza_widoku(czas_analizy_utc)
    widok["status"] = quant_candle.STATUS_BLEDNE
    widok["powod"] = powod or "błędne OHLC — badanie wstrzymane"
    widok["inwentaryzacja"] = inwentaryzacja or inwentaryzacja_danych([])
    return widok


def pusty_widok() -> dict:
    return widok_braku("jeszcze nie zbadano zamkniętych świec")


def zbadaj_formacje(
    swiece: list[dict] | None,
    *,
    widok_swiec: dict | None = None,
    kwotowania_zsynchronizowane=None,
    ticker_ostatnie=None,
    diagnostyka_prob=None,
    czas_analizy_utc: str | None = None,
    interwal_s: int = quant_candle.INTERWAL_SWIECY_S,
) -> dict:
    """Liczy brutto zmiany ceny po formacjach. Bez HTTP, bez zleceń, bez przyszłości w rozpoznawaniu."""
    czas = czas_analizy_utc or _utc_teraz()
    inwentarz = inwentaryzacja_danych(
        swiece,
        kwotowania_zsynchronizowane=kwotowania_zsynchronizowane,
        ticker_ostatnie=ticker_ostatnie,
        diagnostyka_prob=diagnostyka_prob,
    )
    meta = widok_swiec if isinstance(widok_swiec, dict) else {}
    status_zrodla = meta.get("status") or ""
    powod_zrodla = meta.get("powod") or ""

    if status_zrodla == quant_candle.STATUS_BLAD:
        return widok_bledu(powod_zrodla or "błąd pobrania świec Krakena", czas, inwentarz)
    if status_zrodla == quant_candle.STATUS_BLEDNE:
        return widok_blednych(powod_zrodla or "błędne OHLC", czas, inwentarz)

    zamkniete = [item for item in (swiece or []) if isinstance(item, dict)]
    if not zamkniete:
        powod = powod_zrodla or inwentarz["formacje_swiece"].get("powod") or "brak zamkniętych świec"
        if status_zrodla == quant_candle.STATUS_BRAK or not status_zrodla:
            return widok_braku(powod, czas, inwentarz)
        if status_zrodla == quant_candle.STATUS_NIEAKTUALNE:
            widok = widok_braku(powod, czas, inwentarz)
            widok["status"] = quant_candle.STATUS_NIEAKTUALNE
            return widok
        return widok_braku(powod, czas, inwentarz)

    zmiany_bazy: dict[int, list[float]] = {horyzont: [] for horyzont in HORYZONTY_SWIEC}
    zmiany_formacji: dict[str, dict[int, list[float]]] = {
        nazwa: {horyzont: [] for horyzont in HORYZONTY_SWIEC} for nazwa in FORMACJE
    }
    zmiany_oznaczen: dict[str, dict[int, list[float]]] = {
        nazwa: {horyzont: [] for horyzont in HORYZONTY_SWIEC} for nazwa in OZNACZENIA
    }

    for indeks in range(len(zamkniete)):
        rozpoznana = rozpoznaj_w_chwili(zamkniete, indeks, interwal_s)
        formacja = rozpoznana.get("formacja")
        oznaczenia: list[str] = []
        widziane_oznaczenia: set[str] = set()
        for nazwa in rozpoznana.get("oznaczenia") or []:
            if nazwa not in zmiany_oznaczen or nazwa in widziane_oznaczenia:
                continue
            widziane_oznaczenia.add(nazwa)
            oznaczenia.append(nazwa)
        for horyzont in HORYZONTY_SWIEC:
            if not horyzont_kompletny(zamkniete, indeks, horyzont, interwal_s):
                continue
            zmiana = zmiana_ceny(zamkniete[indeks], zamkniete[indeks + horyzont])
            if zmiana is None:
                continue
            zmiany_bazy[horyzont].append(zmiana)
            if formacja in zmiany_formacji:
                zmiany_formacji[formacja][horyzont].append(zmiana)
            for nazwa in oznaczenia:
                zmiany_oznaczen[nazwa][horyzont].append(zmiana)

    baza = {}
    formacje_widok = {}
    oznaczenia_widok = {}
    for horyzont in HORYZONTY_SWIEC:
        baza[str(horyzont)] = {
            **statystyki_zmian(zmiany_bazy[horyzont]),
            "horyzont_swiec": horyzont,
            "horyzont_minuty": minuty_horyzontu(horyzont),
        }
    for nazwa in FORMACJE:
        horyzonty = {}
        for horyzont in HORYZONTY_SWIEC:
            stats = statystyki_zmian(zmiany_formacji[nazwa][horyzont])
            horyzonty[str(horyzont)] = {
                **stats,
                "horyzont_swiec": horyzont,
                "horyzont_minuty": minuty_horyzontu(horyzont),
                "porownanie": _porownanie(stats, baza[str(horyzont)]),
            }
        formacje_widok[nazwa] = {
            "etykieta": ETYKIETY_FORMACJI[nazwa],
            "horyzonty": horyzonty,
        }
    for nazwa in OZNACZENIA:
        horyzonty = {}
        for horyzont in HORYZONTY_SWIEC:
            stats = statystyki_zmian(zmiany_oznaczen[nazwa][horyzont])
            horyzonty[str(horyzont)] = {
                **stats,
                "horyzont_swiec": horyzont,
                "horyzont_minuty": minuty_horyzontu(horyzont),
                "porownanie": _porownanie(stats, baza[str(horyzont)]),
            }
        oznaczenia_widok[nazwa] = {
            "etykieta": ETYKIETY_OZNACZEN[nazwa],
            "horyzonty": horyzonty,
        }

    widok = _baza_widoku(czas)
    widok["inwentaryzacja"] = inwentarz
    widok["formacje"] = formacje_widok
    widok["oznaczenia"] = oznaczenia_widok
    widok["nakladanie"] = NAKLADANIE
    widok["baza"] = baza
    widok["poczatek_utc"] = inwentarz["formacje_swiece"]["poczatek_utc"]
    widok["koniec_utc"] = inwentarz["formacje_swiece"]["koniec_utc"]
    widok["liczba_swiec"] = len(zamkniete)
    widok["powod"] = ""
    if status_zrodla == quant_candle.STATUS_NIEAKTUALNE:
        widok["status"] = quant_candle.STATUS_NIEAKTUALNE
        widok["powod"] = powod_zrodla or "dane świec nieaktualne"
    else:
        widok["status"] = quant_candle.STATUS_OK
    return widok


def stan_agenta(widok: dict) -> tuple[str, str]:
    status = widok.get("status") or quant_candle.STATUS_BRAK
    if status == quant_candle.STATUS_BLAD:
        return "BLAD", "Błąd danych. " + (widok.get("powod") or "Źródło świec nie dało historii.")
    if status == quant_candle.STATUS_BLEDNE:
        return "BLAD", "Błędne OHLC. " + (widok.get("powod") or "Dane świec odrzucone.")
    if status == quant_candle.STATUS_BRAK:
        return "CZEKA", "Brak danych. " + (widok.get("powod") or "Brak zamkniętych świec do badania.")
    luka = (widok.get("inwentaryzacja") or {}).get("strategia_luk") or {}
    dopisek_luki = " Strategia luk: " + (luka.get("powod") or BRAK_HISTORII_LUK) + "."
    if status == quant_candle.STATUS_NIEAKTUALNE:
        return (
            "CZEKA",
            "Nieaktualne. "
            + (widok.get("powod") or "Ostatnia świeca jest za stara.")
            + " "
            + str(widok.get("liczba_swiec") or 0)
            + " zamkniętych świec Kraken SOL/USD 5 min. To nie jest test luk."
            + dopisek_luki
            + " "
            + OSTRZEZENIE_WYNIKU,
        )
    return (
        "AKTYWNY",
        "Kraken public OHLC SOL/USD 5 min. "
        + str(widok.get("liczba_swiec") or 0)
        + " zamkniętych świec. Formacje doji, młot, objęcie oraz oznaczenia star, inside, outside. "
        "Oznaczenia mogą się nakładać z formacją. To nie jest test strategii luk."
        + dopisek_luki
        + " "
        + OSTRZEZENIE_WYNIKU,
    )
