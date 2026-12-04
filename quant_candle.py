"""Analiza zamkniętych świec SOL/USD z publicznego API Krakena.

Źródło: GET https://api.kraken.com/0/public/OHLC?pair=SOLUSD&interval=5
Dokumentacja: https://docs.kraken.com/api/docs/rest-api/get-ohlc-data
To nie są świece puli DEX. Quant Candle tylko analizuje; nie składa zleceń
i nie zmienia strategii Scouta, Validatora, Risk Engine ani ExecutionTradera.

Jawne reguły formacji (ostatnia zamknięta świeca, objęcie wymaga poprzedniej):

Doji
    body = |close − open|, zakres = high − low.
    Doji, gdy zakres = 0 albo body ≤ 10% zakresu, i świeca nie spełnia młota.

Młot
    body > 0,
    dolny knot ≥ 2 · body,
    górny knot ≤ 0,25 · body,
    dolny knot ≥ 60% zakresu.
    Młot ma pierwszeństwo przed doji.

Objęcie wzrostowe
    Dwie ciągłe zamknięte świece (różnica czasu = 5 min).
    Poprzednia: close < open. Bieżąca: close > open.
    Korpus bieżącej pokrywa korpus poprzedniej:
    open_bieżąca ≤ close_poprzednia oraz close_bieżąca ≥ open_poprzednia.

Objęcie spadkowe
    Dwie ciągłe zamknięte świece.
    Poprzednia: close > open. Bieżąca: close < open.
    open_bieżąca ≥ close_poprzednia oraz close_bieżąca ≤ open_poprzednia.

Oznaczenia dodatkowe (mogą współistnieć z powyższą formacją):

Gwiazda (star)
    body > 0,
    górny knot ≥ 2 · body,
    dolny knot ≤ body.
    To geometria świecy z długim górnym knotem, nie deklaracja odwrócenia trendu.

Inside
    Poprzednia poprawna, zamknięta świeca i ciągłość 5 min.
    high bieżącej < high poprzedniej oraz low bieżącej > low poprzedniej.

Outside
    Poprzednia poprawna, zamknięta świeca i ciągłość 5 min.
    high bieżącej > high poprzedniej oraz low bieżącej < low poprzedniej.

Formacje dwuświecowe bez ciągłości czasu nie są oceniane.
Otwarty (trwający) okres Krakena odpada jako ostatni wiersz odpowiedzi
oraz gdy start + 5 min > teraz. Tego nie zastępuje porównanie czasu świecy
z polem last API.
Rozpoznana formacja nie jest gwarancją ruchu ceny ani zgodą na handel.
Zero wolumenu zostaje zerem.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

INTERWAL_SWIECY_MIN = 5
INTERWAL_SWIECY_S = INTERWAL_SWIECY_MIN * 60
PARA = "SOL/USD"
PARA_API = "SOLUSD"
URL_KRAKEN_OHLC = "https://api.kraken.com/0/public/OHLC?pair=SOLUSD&interval=5"
ZRODLO = "Kraken public REST OHLC"
ZRODLO_OPIS = (
    "Publiczne API Krakena GET /0/public/OHLC, para SOLUSD, interwał 5 minut. "
    "To nie są świece puli DEX."
)
DOKUMENTACJA = "https://docs.kraken.com/api/docs/rest-api/get-ohlc-data"
PROG_DOJI = 0.10
PROG_MLOT_KNOT = 2.0
PROG_MLOT_GORA = 0.25
PROG_MLOT_UDZIAL = 0.60
# Ostatnia zamknięta jest nieaktualna, gdy minął kolejny pełny interwał 5 min.
PROG_NIEAKTUALNE_S = INTERWAL_SWIECY_S
OSTRZEZENIE_FORMACJI = (
    "Formacja nie jest gwarancją ruchu ceny ani zgodą na handel."
)

STATUS_OK = "ok"
STATUS_BRAK = "brak_danych"
STATUS_BLAD = "blad_pobrania"
STATUS_NIEAKTUALNE = "nieaktualne"
STATUS_BLEDNE = "bledne_dane"

FORMACJA_DOJI = "doji"
FORMACJA_MLOT = "mlot"
FORMACJA_OBJECIE_WZROSTOWE = "objecie_wzrostowe"
FORMACJA_OBJECIE_SPADKOWE = "objecie_spadkowe"
FORMACJA_BRAK = "brak"
OZNACZENIE_STAR = "star"
OZNACZENIE_INSIDE = "inside"
OZNACZENIE_OUTSIDE = "outside"
PROG_STAR_KNOT = 2.0
OSTRZEZENIE_GWIAZDY = (
    "To geometria świecy z długim górnym knotem, nie deklaracja odwrócenia trendu."
)


def _liczba(value) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        liczba = float(str(value).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(liczba):
        return None
    return liczba


def _cena(value) -> float | None:
    liczba = _liczba(value)
    if liczba is None or liczba <= 0:
        return None
    return liczba


def _nieujemna(value) -> float | None:
    liczba = _liczba(value)
    if liczba is None or liczba < 0:
        return None
    return liczba


def _unix(value) -> int | None:
    liczba = _liczba(value)
    if liczba is None or liczba <= 0:
        return None
    znacznik = int(liczba)
    if znacznik <= 0:
        return None
    return znacznik


def _utc(znacznik: int | None) -> str | None:
    if znacznik is None:
        return None
    return datetime.fromtimestamp(znacznik, timezone.utc).isoformat(timespec="seconds")


def _teraz_unix(teraz) -> int:
    if teraz is None:
        return int(datetime.now(timezone.utc).timestamp())
    if isinstance(teraz, datetime):
        if teraz.tzinfo is None:
            teraz = teraz.replace(tzinfo=timezone.utc)
        return int(teraz.timestamp())
    znacznik = _unix(teraz)
    if znacznik is None:
        return int(datetime.now(timezone.utc).timestamp())
    return znacznik


def swieca_zamknieta(czas_unix: int, teraz_unix: int, interwal_s: int = INTERWAL_SWIECY_S) -> bool:
    """Granica: czas startu + interwał ≤ teraz. Równość oznacza zamknięcie."""
    return czas_unix + interwal_s <= teraz_unix


def czas_zamkniecia(czas_unix: int, interwal_s: int = INTERWAL_SWIECY_S) -> int:
    return czas_unix + interwal_s


def usun_otwarta_kraken(wiersze: list) -> list:
    """Ostatni wiersz Krakena to bieżący, niezatwierdzony okres. Zawsze odpada."""
    if len(wiersze) <= 1:
        return []
    return list(wiersze[:-1])


def _tozsama(a: dict, b: dict) -> bool:
    pola = ("open", "high", "low", "close", "volume", "vwap", "count")
    for pole in pola:
        lewa = a.get(pole)
        prawa = b.get(pole)
        if lewa is None and prawa is None:
            continue
        if lewa is None or prawa is None:
            return False
        if isinstance(lewa, float) or isinstance(prawa, float):
            if not math.isclose(float(lewa), float(prawa), rel_tol=0.0, abs_tol=1e-12):
                return False
        elif lewa != prawa:
            return False
    return True


def waliduj_wiersz(wiersz, interwal_s: int = INTERWAL_SWIECY_S) -> tuple[dict | None, str | None]:
    """Poprawna świeca albo powód odrzucenia. Zero wolumenu zostaje zerem."""
    if not isinstance(wiersz, (list, tuple)) or len(wiersz) < 7:
        return None, "wiersz OHLC ma za mało pól"
    czas = _unix(wiersz[0])
    if czas is None:
        return None, "niepoprawny czas świecy"
    if czas % interwal_s != 0:
        return None, "czas świecy nie jest wielokrotnością interwału 5 min"
    open_ = _cena(wiersz[1])
    high = _cena(wiersz[2])
    low = _cena(wiersz[3])
    close = _cena(wiersz[4])
    if None in (open_, high, low, close):
        return None, "niepoprawna cena OHLC"
    vwap = _nieujemna(wiersz[5]) if len(wiersz) > 5 else 0.0
    if vwap is None:
        return None, "niepoprawny vwap"
    volume = _nieujemna(wiersz[6]) if len(wiersz) > 6 else None
    if volume is None:
        return None, "niepoprawny wolumen"
    count = _nieujemna(wiersz[7]) if len(wiersz) > 7 else 0.0
    if count is None:
        return None, "niepoprawna liczba transakcji"
    if high < low:
        return None, "high jest mniejsze niż low"
    if high < open_ or high < close:
        return None, "high jest mniejsze niż open albo close"
    if low > open_ or low > close:
        return None, "low jest większe niż open albo close"
    return {
        "czas": czas,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "vwap": vwap,
        "volume": volume,
        "count": int(count),
        "czas_utc": _utc(czas),
        "czas_zamkniecia": czas_zamkniecia(czas, interwal_s),
        "czas_zamkniecia_utc": _utc(czas_zamkniecia(czas, interwal_s)),
    }, None


def parsuj_kraken_ohlc(payload) -> tuple[list, int | None]:
    """Surowe wiersze OHLC i pole last. Błędy API rzucają ValueError."""
    if not isinstance(payload, dict):
        raise ValueError("odpowiedź OHLC nie jest obiektem JSON")
    bledy = payload.get("error") or []
    if isinstance(bledy, str):
        bledy = [bledy]
    elif not isinstance(bledy, (list, tuple)):
        bledy = [bledy]
    if bledy:
        raise ValueError("Kraken OHLC: " + "; ".join(str(item) for item in bledy))
    wynik = payload.get("result")
    if not isinstance(wynik, dict):
        raise ValueError("brak result OHLC")
    last = _unix(wynik.get("last"))
    wiersze = None
    for klucz, wartosc in wynik.items():
        if klucz == "last":
            continue
        if isinstance(wartosc, list):
            wiersze = wartosc
            break
    if wiersze is None:
        raise ValueError("brak tablicy OHLC")
    return list(wiersze), last


def przygotuj_zamkniete(
    wiersze: list,
    teraz=None,
    *,
    usun_ostatnia: bool = True,
    interwal_s: int = INTERWAL_SWIECY_S,
) -> dict:
    """Waliduje, odrzuca otwarte, duplikaty i błędne OHLC. Nie pobiera sieci."""
    teraz_unix = _teraz_unix(teraz)
    odrzucone: list[str] = []
    surowe = usun_otwarta_kraken(wiersze) if usun_ostatnia else list(wiersze)
    if usun_ostatnia and wiersze:
        odrzucone.append(
            "odrzucono otwartą świecę Krakena (ostatni wiersz to niezatwierdzony okres)"
        )
    if not surowe:
        return {
            "swiece": [],
            "odrzucone": odrzucone,
            "sprzeczne": 0,
            "luki": 0,
            "teraz_unix": teraz_unix,
            "powod": "brak zamkniętej świecy po odrzuceniu otwartego okresu Krakena",
        }

    poprawne: list[dict] = []
    for wiersz in surowe:
        swieca, powod = waliduj_wiersz(wiersz, interwal_s)
        if swieca is None:
            odrzucone.append(powod or "błędny wiersz OHLC")
            continue
        if not swieca_zamknieta(swieca["czas"], teraz_unix, interwal_s):
            odrzucone.append(
                "odrzucono świecę, która jeszcze się nie zamknęła "
                f"(start {swieca['czas_utc']}, granica {swieca['czas_zamkniecia_utc']})"
            )
            continue
        poprawne.append(swieca)

    po_czasie: dict[int, dict] = {}
    sprzeczne: set[int] = set()
    for swieca in poprawne:
        czas = swieca["czas"]
        if czas in sprzeczne:
            continue
        poprzednia = po_czasie.get(czas)
        if poprzednia is None:
            po_czasie[czas] = swieca
            continue
        if _tozsama(poprzednia, swieca):
            continue
        sprzeczne.add(czas)
        po_czasie.pop(czas, None)
        odrzucone.append(
            f"sprzeczny duplikat o czasie {swieca['czas_utc']} — oba wiersze odrzucone"
        )

    uporzadkowane = [po_czasie[klucz] for klucz in sorted(po_czasie)]
    luki = 0
    for poprzednia, biezaca in zip(uporzadkowane, uporzadkowane[1:]):
        if biezaca["czas"] - poprzednia["czas"] != interwal_s:
            luki += 1
    powod = ""
    if not uporzadkowane:
        if sprzeczne:
            powod = "po odrzuceniu sprzecznych duplikatów nie zostało zamkniętej świecy"
        elif any("niepoprawn" in item or "high" in item or "low" in item for item in odrzucone):
            powod = "po odrzuceniu błędnego OHLC nie zostało zamkniętej świecy"
        else:
            powod = "brak zamkniętej świecy"
    return {
        "swiece": uporzadkowane,
        "odrzucone": odrzucone,
        "sprzeczne": len(sprzeczne),
        "luki": luki,
        "teraz_unix": teraz_unix,
        "powod": powod,
    }


def _ciagle(poprzednia: dict, biezaca: dict, interwal_s: int = INTERWAL_SWIECY_S) -> bool:
    return biezaca["czas"] - poprzednia["czas"] == interwal_s


def _korpus(swieca: dict) -> float:
    return abs(swieca["close"] - swieca["open"])


def _zakres(swieca: dict) -> float:
    return swieca["high"] - swieca["low"]


def _dolny_knot(swieca: dict) -> float:
    return min(swieca["open"], swieca["close"]) - swieca["low"]


def _gorny_knot(swieca: dict) -> float:
    return swieca["high"] - max(swieca["open"], swieca["close"])


def jest_mlotem(swieca: dict) -> bool:
    body = _korpus(swieca)
    zakres = _zakres(swieca)
    if body <= 0 or zakres <= 0:
        return False
    dolny = _dolny_knot(swieca)
    gorny = _gorny_knot(swieca)
    return (
        dolny + 1e-12 >= PROG_MLOT_KNOT * body
        and gorny <= PROG_MLOT_GORA * body + 1e-12
        and dolny + 1e-12 >= PROG_MLOT_UDZIAL * zakres
    )


def jest_doji(swieca: dict) -> bool:
    if jest_mlotem(swieca):
        return False
    zakres = _zakres(swieca)
    body = _korpus(swieca)
    if zakres == 0:
        return True
    return body <= PROG_DOJI * zakres


def jest_objeciem_wzrostowym(poprzednia: dict, biezaca: dict) -> bool:
    if poprzednia["close"] >= poprzednia["open"]:
        return False
    if biezaca["close"] <= biezaca["open"]:
        return False
    return biezaca["open"] <= poprzednia["close"] and biezaca["close"] >= poprzednia["open"]


def jest_objeciem_spadkowym(poprzednia: dict, biezaca: dict) -> bool:
    if poprzednia["close"] <= poprzednia["open"]:
        return False
    if biezaca["close"] >= biezaca["open"]:
        return False
    return biezaca["open"] >= poprzednia["close"] and biezaca["close"] <= poprzednia["open"]


def jest_gwiazda(swieca: dict) -> bool:
    """Star: dodatni korpus, długi górny knot. Nie jest sygnałem odwrócenia."""
    body = _korpus(swieca)
    if body <= 0:
        return False
    gorny = _gorny_knot(swieca)
    dolny = _dolny_knot(swieca)
    return gorny + 1e-12 >= PROG_STAR_KNOT * body and dolny <= body + 1e-12


def jest_inside(poprzednia: dict, biezaca: dict) -> bool:
    return biezaca["high"] < poprzednia["high"] and biezaca["low"] > poprzednia["low"]


def jest_outside(poprzednia: dict, biezaca: dict) -> bool:
    return biezaca["high"] > poprzednia["high"] and biezaca["low"] < poprzednia["low"]


def oznacz_dodatkowe(swiece: list[dict], interwal_s: int = INTERWAL_SWIECY_S) -> list[str]:
    """Star, inside i outside. Inside/outside tylko przy ciągłej poprzedniej zamkniętej."""
    if not swiece:
        return []
    biezaca = swiece[-1]
    wynik: list[str] = []
    if jest_gwiazda(biezaca):
        wynik.append(OZNACZENIE_STAR)
    if len(swiece) >= 2:
        poprzednia = swiece[-2]
        if _ciagle(poprzednia, biezaca, interwal_s):
            if jest_inside(poprzednia, biezaca):
                wynik.append(OZNACZENIE_INSIDE)
            if jest_outside(poprzednia, biezaca):
                wynik.append(OZNACZENIE_OUTSIDE)
    return wynik


def _uzasadnienie_oznaczen(oznaczenia: list[str]) -> str:
    czesci = []
    if OZNACZENIE_STAR in oznaczenia:
        czesci.append(
            "Gwiazda: korpus dodatni, górny knot co najmniej dwukrotnie dłuższy od korpusu, "
            "dolny knot nie dłuższy od korpusu. " + OSTRZEZENIE_GWIAZDY
        )
    if OZNACZENIE_INSIDE in oznaczenia:
        czesci.append(
            "Inside: high bieżącej jest poniżej high poprzedniej, "
            "low bieżącej powyżej low poprzedniej, przy ciągłości 5 min."
        )
    if OZNACZENIE_OUTSIDE in oznaczenia:
        czesci.append(
            "Outside: high bieżącej jest powyżej high poprzedniej, "
            "low bieżącej poniżej low poprzedniej, przy ciągłości 5 min."
        )
    tekst = " ".join(czesci)
    if tekst:
        tekst += " " + OSTRZEZENIE_FORMACJI
    return tekst


def _z_oznaczeniami(wynik: dict, swiece: list[dict], interwal_s: int) -> dict:
    oznaczenia = oznacz_dodatkowe(swiece, interwal_s)
    wynik["oznaczenia"] = list(oznaczenia)
    dopisek = _uzasadnienie_oznaczen(oznaczenia)
    if dopisek:
        baza = (wynik.get("uzasadnienie") or "").rstrip()
        wynik["uzasadnienie"] = (baza + " " + dopisek).strip()
    return wynik


def rozpoznaj_formacje(swiece: list[dict], interwal_s: int = INTERWAL_SWIECY_S) -> dict:
    """Główna formacja plus dodatkowe oznaczenia. Objęcie, inside i outside tylko przy ciągłości."""
    if not swiece:
        return {
            "formacja": None,
            "oznaczenia": [],
            "uzasadnienie": "Brak zamkniętej świecy do oceny formacji. " + OSTRZEZENIE_FORMACJI,
            "ciagle": False,
        }
    biezaca = swiece[-1]
    ciagle = False
    wynik = None
    if len(swiece) >= 2:
        poprzednia = swiece[-2]
        ciagle = _ciagle(poprzednia, biezaca, interwal_s)
        if ciagle:
            if jest_objeciem_wzrostowym(poprzednia, biezaca):
                wynik = {
                    "formacja": FORMACJA_OBJECIE_WZROSTOWE,
                    "uzasadnienie": (
                        "Objęcie wzrostowe: poprzednia świeca ma close poniżej open, "
                        "bieżąca ma close powyżej open, a jej korpus pokrywa korpus poprzedniej. "
                        + OSTRZEZENIE_FORMACJI
                    ),
                    "ciagle": True,
                }
            elif jest_objeciem_spadkowym(poprzednia, biezaca):
                wynik = {
                    "formacja": FORMACJA_OBJECIE_SPADKOWE,
                    "uzasadnienie": (
                        "Objęcie spadkowe: poprzednia świeca ma close powyżej open, "
                        "bieżąca ma close poniżej open, a jej korpus pokrywa korpus poprzedniej. "
                        + OSTRZEZENIE_FORMACJI
                    ),
                    "ciagle": True,
                }
    if wynik is None and jest_mlotem(biezaca):
        wynik = {
            "formacja": FORMACJA_MLOT,
            "uzasadnienie": (
                "Młot: korpus dodatni, dolny knot co najmniej dwukrotnie dłuższy od korpusu "
                "i stanowi co najmniej 60% zakresu, górny knot najwyżej 25% korpusu. "
                + OSTRZEZENIE_FORMACJI
            ),
            "ciagle": ciagle,
        }
    if wynik is None and jest_doji(biezaca):
        wynik = {
            "formacja": FORMACJA_DOJI,
            "uzasadnienie": (
                "Doji: |close − open| nie przekracza 10% zakresu high − low "
                "(albo wszystkie ceny są równe). "
                + OSTRZEZENIE_FORMACJI
            ),
            "ciagle": ciagle,
        }
    if wynik is None and len(swiece) >= 2 and not ciagle:
        wynik = {
            "formacja": FORMACJA_BRAK,
            "uzasadnienie": (
                "Między świecami jest luka czasu — formacji dwuświecowej nie oceniam. "
                "Ostatnia świeca nie spełnia reguł młota ani doji. "
                + OSTRZEZENIE_FORMACJI
            ),
            "ciagle": False,
        }
    if wynik is None:
        wynik = {
            "formacja": FORMACJA_BRAK,
            "uzasadnienie": (
                "Brak doji, młota i objęcia według jawnych reguł na zamkniętych świecach. "
                + OSTRZEZENIE_FORMACJI
            ),
            "ciagle": ciagle,
        }
    return _z_oznaczeniami(wynik, swiece, interwal_s)


def _ohlcv(swieca: dict | None) -> dict | None:
    if not swieca:
        return None
    return {
        "open": swieca["open"],
        "high": swieca["high"],
        "low": swieca["low"],
        "close": swieca["close"],
        "volume": swieca["volume"],
        "czas_unix": swieca["czas"],
        "czas_utc": swieca["czas_utc"],
        "czas_zamkniecia_unix": swieca["czas_zamkniecia"],
        "czas_zamkniecia_utc": swieca["czas_zamkniecia_utc"],
    }


def _baza_widoku(czas_pobrania_utc: str | None = None) -> dict:
    return {
        "zrodlo": ZRODLO,
        "zrodlo_opis": ZRODLO_OPIS,
        "dokumentacja": DOKUMENTACJA,
        "para": PARA,
        "para_api": PARA_API,
        "interwal": f"{INTERWAL_SWIECY_MIN} min",
        "interwal_s": INTERWAL_SWIECY_S,
        "url": URL_KRAKEN_OHLC,
        "czas_pobrania_utc": czas_pobrania_utc,
        "czas_zamkniecia_utc": None,
        "ohlcv": None,
        "formacja": None,
        "oznaczenia": [],
        "uzasadnienie": "",
        "powod": "",
        "ciagle": False,
        "nie_jest_sygnalem": True,
        "wyslano_on_chain": "nie",
        "dry_run": True,
        "dex": False,
    }


def widok_bledu_pobrania(powod: str, czas_pobrania_utc: str | None = None) -> dict:
    widok = _baza_widoku(czas_pobrania_utc)
    widok["status"] = STATUS_BLAD
    widok["powod"] = powod or "błąd pobrania świec Krakena"
    widok["uzasadnienie"] = widok["powod"] + " " + OSTRZEZENIE_FORMACJI
    return widok


def widok_braku(powod: str, czas_pobrania_utc: str | None = None) -> dict:
    widok = _baza_widoku(czas_pobrania_utc)
    widok["status"] = STATUS_BRAK
    widok["powod"] = powod or "brak danych OHLC"
    widok["uzasadnienie"] = widok["powod"] + " " + OSTRZEZENIE_FORMACJI
    return widok


def analizuj_swiece(payload, teraz=None, czas_pobrania_utc: str | None = None) -> dict:
    """Pełna analiza z odpowiedzi Krakena. Bez sieci i bez zleceń."""
    if czas_pobrania_utc is None:
        czas_pobrania_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        wiersze, _last = parsuj_kraken_ohlc(payload)
    except ValueError as error:
        return widok_bledu_pobrania(str(error), czas_pobrania_utc)
    przygotowane = przygotuj_zamkniete(wiersze, teraz=teraz)
    swiece = przygotowane["swiece"]
    if not swiece:
        powod = przygotowane["powod"] or "brak zamkniętej świecy"
        if przygotowane["sprzeczne"] or any(
            "niepoprawn" in item or "high" in item or "low" in item
            for item in przygotowane["odrzucone"]
        ):
            widok = _baza_widoku(czas_pobrania_utc)
            widok["status"] = STATUS_BLEDNE
            widok["powod"] = powod
            widok["uzasadnienie"] = powod + " " + OSTRZEZENIE_FORMACJI
            widok["odrzucone"] = list(przygotowane["odrzucone"])
            return widok
        widok = widok_braku(powod, czas_pobrania_utc)
        widok["odrzucone"] = list(przygotowane["odrzucone"])
        return widok

    ostatnia = swiece[-1]
    formacja = rozpoznaj_formacje(swiece)
    teraz_unix = przygotowane["teraz_unix"]
    wiek = teraz_unix - ostatnia["czas_zamkniecia"]
    nieaktualne = wiek >= PROG_NIEAKTUALNE_S
    widok = _baza_widoku(czas_pobrania_utc)
    widok["ohlcv"] = _ohlcv(ostatnia)
    widok["czas_zamkniecia_utc"] = ostatnia["czas_zamkniecia_utc"]
    widok["formacja"] = formacja["formacja"]
    widok["oznaczenia"] = list(formacja.get("oznaczenia") or [])
    widok["uzasadnienie"] = formacja["uzasadnienie"]
    widok["ciagle"] = formacja["ciagle"]
    widok["odrzucone"] = list(przygotowane["odrzucone"])
    widok["luki"] = przygotowane["luki"]
    widok["liczba_zamknietych"] = len(swiece)
    if nieaktualne:
        widok["status"] = STATUS_NIEAKTUALNE
        widok["powod"] = (
            "dane nieaktualne: ostatnia zamknięta świeca zakończyła się "
            f"{ostatnia['czas_zamkniecia_utc']}, minął kolejny interwał 5 min"
        )
        widok["uzasadnienie"] = widok["powod"] + " " + formacja["uzasadnienie"]
        return widok
    widok["status"] = STATUS_OK
    widok["powod"] = ""
    return widok


def stan_agenta(widok: dict) -> tuple[str, str]:
    status = widok.get("status") or STATUS_BRAK
    formacja = widok.get("formacja")
    if status == STATUS_BLAD:
        return "BLAD", "Błąd pobrania. " + (widok.get("powod") or "Źródło OHLC nie odpowiedziało.")
    if status == STATUS_BLEDNE:
        return "BLAD", "Błędne OHLC. " + (widok.get("powod") or "Dane świec odrzucone.")
    if status == STATUS_BRAK:
        return "CZEKA", "Brak danych. " + (widok.get("powod") or "Brak zamkniętej świecy.")
    if status == STATUS_NIEAKTUALNE:
        return "CZEKA", "Nieaktualne. " + (widok.get("powod") or "Ostatnia świeca jest za stara.")
    etykieta = {
        FORMACJA_DOJI: "doji",
        FORMACJA_MLOT: "młot",
        FORMACJA_OBJECIE_WZROSTOWE: "objęcie wzrostowe",
        FORMACJA_OBJECIE_SPADKOWE: "objęcie spadkowe",
        FORMACJA_BRAK: "brak formacji",
    }.get(formacja, "analiza")
    return (
        "AKTYWNY",
        "Kraken public OHLC SOL/USD 5 min. "
        + etykieta.capitalize()
        + ". "
        + OSTRZEZENIE_FORMACJI,
    )


def pusty_widok() -> dict:
    return widok_braku("jeszcze nie pobrano świec Krakena")


def zamkniete_z_payload(payload, teraz=None) -> dict:
    """Zamknięte świece z już pobranej odpowiedzi OHLC. Bez sieci i bez widoku panelu."""
    try:
        wiersze, _last = parsuj_kraken_ohlc(payload)
    except ValueError as error:
        return {
            "swiece": [],
            "odrzucone": [str(error)],
            "sprzeczne": 0,
            "luki": 0,
            "powod": str(error),
        }
    return przygotuj_zamkniete(wiersze, teraz=teraz)
