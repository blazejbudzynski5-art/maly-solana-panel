"""Raport dzienny panelu. Dzień liczy się według Europe/Warsaw."""

from __future__ import annotations

import csv
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from cenzura import cenzuruj_tekst, krotki_blad, sekrety
from network_alert import WARSAW, _fmt_warsaw
from sciezki import katalog_historia


SKLADNIKI = ("siec", "dns", "api", "http")


def parsuj_dzien(tekst: str) -> date:
    """YYYY-MM-DD. Zły kalendarz i inny kształt odpadają."""
    surowe = str(tekst).strip()
    if len(surowe) != 10 or surowe[4] != "-" or surowe[7] != "-":
        raise ValueError("Niepoprawna data. Oczekiwano YYYY-MM-DD.")
    rok_txt, mies_txt, dzien_txt = surowe.split("-")
    if not (rok_txt.isdigit() and mies_txt.isdigit() and dzien_txt.isdigit()):
        raise ValueError("Niepoprawna data. Oczekiwano YYYY-MM-DD.")
    try:
        return date(int(rok_txt), int(mies_txt), int(dzien_txt))
    except ValueError:
        raise ValueError("Niepoprawna data. Oczekiwano YYYY-MM-DD.") from None


def dzien_warszawa(teraz: datetime | None = None) -> date:
    if teraz is None:
        teraz = datetime.now(WARSAW)
    elif teraz.tzinfo is None:
        teraz = teraz.replace(tzinfo=timezone.utc)
    return teraz.astimezone(WARSAW).date()


def _czas(value) -> datetime | None:
    if value is None:
        return None
    tekst = str(value).strip()
    if not tekst:
        return None
    try:
        dt = datetime.fromisoformat(tekst)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _okno(dzien: date, teraz: datetime) -> tuple[datetime, datetime, bool]:
    if teraz.tzinfo is None:
        teraz = teraz.replace(tzinfo=timezone.utc)
    else:
        teraz = teraz.astimezone(WARSAW)
    start = datetime(dzien.year, dzien.month, dzien.day, tzinfo=WARSAW)
    koniec_dnia = start + timedelta(days=1)
    if teraz < start:
        return start, start, True
    if teraz < koniec_dnia:
        return start, teraz, False
    return start, koniec_dnia, False


def _czytaj_csv(sciezka) -> list[dict] | None:
    if not sciezka.is_file():
        return None
    try:
        with sciezka.open("r", encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))
    except (OSError, csv.Error, UnicodeError):
        return None


def _segmenty(wiersze: list[dict]) -> list[tuple[datetime, datetime | None, dict]]:
    pary = []
    for wiersz in wiersze:
        czas = _czas(wiersz.get("czas_utc"))
        if czas is None:
            continue
        pary.append((czas, wiersz))
    pary.sort(key=lambda item: item[0])
    wynik = []
    for indeks, (czas, wiersz) in enumerate(pary):
        koniec = pary[indeks + 1][0] if indeks + 1 < len(pary) else None
        wynik.append((czas, koniec, wiersz))
    return wynik


def _nakladanie(start: datetime, koniec: datetime | None, od: datetime, do: datetime) -> float:
    lewy = max(start, od)
    prawy = do if koniec is None else min(koniec, do)
    if prawy <= lewy:
        return 0.0
    return (prawy - lewy).total_seconds()


def _klasa(wiersz: dict, skladnik: str) -> str:
    if skladnik == "siec":
        stan = str(wiersz.get("stan") or "").strip().upper()
        if stan == "OK":
            return "ok"
        if stan == "AWARIA":
            return "awaria"
        return "nieznany"
    if skladnik == "http":
        tekst = str(wiersz.get("http") or "").strip()
        if not tekst or tekst.lower() == "none":
            return "nieznany"
        try:
            return "ok" if int(float(tekst)) == 200 else "awaria"
        except ValueError:
            return "nieznany"
    tekst = str(wiersz.get(skladnik) or "").strip()
    if not tekst:
        return "nieznany"
    if tekst.upper() == "OK":
        return "ok"
    return "awaria"


def _pole(wiersz: dict, nazwa: str) -> str:
    wartosc = wiersz.get(nazwa)
    if wartosc is None or not str(wartosc).strip() or str(wartosc).strip().lower() == "none":
        return "brak danych"
    return str(wartosc).strip()


def _puste_skladniki() -> dict:
    return {
        nazwa: {
            "czas_ok_s": None,
            "czas_awarii_s": None,
            "czas_nieznany_s": None,
            "liczba_awarii": None,
            "dostepnosc": None,
        }
        for nazwa in SKLADNIKI
    }


def _podsumuj_awarie(wiersze: list[dict] | None, od: datetime, do: datetime) -> tuple[dict, list | None, int | None]:
    if wiersze is None:
        return _puste_skladniki(), None, None
    segmenty = _segmenty(wiersze)
    if not segmenty:
        return _puste_skladniki(), None, None

    okno = (do - od).total_seconds()
    skladniki = {}
    for nazwa in SKLADNIKI:
        ok_s = 0.0
        awaria_s = 0.0
        nieznany_s = 0.0
        liczba = 0
        for start, koniec, wiersz in segmenty:
            sekundy = _nakladanie(start, koniec, od, do)
            if sekundy <= 0:
                continue
            klasa = _klasa(wiersz, nazwa)
            if klasa == "ok":
                ok_s += sekundy
            elif klasa == "awaria":
                awaria_s += sekundy
                liczba += 1
            else:
                nieznany_s += sekundy
        if segmenty[0][0] > od:
            nieznany_s += min(okno, (min(segmenty[0][0], do) - od).total_seconds())
        znany = ok_s + awaria_s
        if znany <= 0 and nieznany_s <= 0:
            skladniki[nazwa] = {
                "czas_ok_s": None,
                "czas_awarii_s": None,
                "czas_nieznany_s": None,
                "liczba_awarii": 0,
                "dostepnosc": None,
            }
        elif znany <= 0:
            skladniki[nazwa] = {
                "czas_ok_s": None,
                "czas_awarii_s": None,
                "czas_nieznany_s": nieznany_s,
                "liczba_awarii": liczba,
                "dostepnosc": None,
            }
        else:
            skladniki[nazwa] = {
                "czas_ok_s": ok_s,
                "czas_awarii_s": awaria_s,
                "czas_nieznany_s": nieznany_s,
                "liczba_awarii": liczba,
                "dostepnosc": ok_s / znany,
            }

    odcinki = []
    for start, koniec, wiersz in segmenty:
        if _klasa(wiersz, "siec") != "awaria":
            continue
        sekundy = _nakladanie(start, koniec, od, do)
        if sekundy <= 0:
            continue
        lewy = max(start, od)
        prawy = do if koniec is None else min(koniec, do)
        odcinki.append({
            "od": lewy,
            "do": prawy,
            "sekundy": sekundy,
            "dns": _pole(wiersz, "dns"),
            "api": _pole(wiersz, "api"),
            "http": _pole(wiersz, "http"),
            "blad": _pole(wiersz, "blad"),
        })

    alerty = 0
    for start, _koniec, wiersz in segmenty:
        if _klasa(wiersz, "siec") == "awaria" and od <= start < do:
            alerty += 1
    return skladniki, odcinki, alerty


def _liczba_rozjazdow(wiersze: list[dict] | None, od: datetime, do: datetime) -> int | None:
    if wiersze is None:
        return None
    liczba = 0
    for wiersz in wiersze:
        czas = _czas(wiersz.get("czas_utc"))
        if czas is not None and od <= czas < do:
            liczba += 1
    return liczba


def _wnioski(dzien: date, katalog) -> str | None:
    sciezka = katalog / f"wnioski_badacza_{dzien.isoformat()}.md"
    if not sciezka.is_file():
        return None
    try:
        tekst = sciezka.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    tekst = tekst.strip()
    if not tekst:
        return None
    if len(tekst) > 20_000:
        tekst = tekst[:20_000] + "\n…"
    return cenzuruj_tekst(tekst)


def zbierz(dzien: date, teraz: datetime | None = None) -> dict:
    if teraz is None:
        teraz = datetime.now(WARSAW)
    od, do, przyszly = _okno(dzien, teraz)
    katalog = katalog_historia()
    zakazane = sekrety()
    if przyszly or do <= od:
        skladniki = _puste_skladniki()
        odcinki = None
        alerty = None
        rozjazdy = None
    else:
        awarie = _czytaj_csv(katalog / "awarie_sieci.csv")
        skladniki, odcinki, alerty = _podsumuj_awarie(awarie, od, do)
        rozjazdy = _liczba_rozjazdow(_czytaj_csv(katalog / "rozjazdy.csv"), od, do)
        if odcinki is not None:
            for odcinek in odcinki:
                odcinek["blad"] = krotki_blad(odcinek["blad"], zakazane) if odcinek["blad"] != "brak danych" else "brak danych"
                for pole in ("dns", "api", "http"):
                    if odcinek[pole] != "brak danych":
                        odcinek[pole] = cenzuruj_tekst(odcinek[pole], zakazane)
    return {
        "dzien": dzien.isoformat(),
        "strefa": "Europe/Warsaw",
        "od": od,
        "do": do,
        "przyszly": przyszly,
        "skladniki": skladniki,
        "odcinki": odcinki,
        "alerty_sieci": alerty,
        "rozjazdy": rozjazdy,
        "wnioski": _wnioski(dzien, katalog),
    }


def _txt_liczba(wartosc) -> str:
    if wartosc is None:
        return "brak danych"
    if isinstance(wartosc, float):
        return f"{wartosc:.1f}".replace(".", ",")
    return str(wartosc)


def _txt_sekundy(wartosc) -> str:
    if wartosc is None:
        return "brak danych"
    return _txt_liczba(float(wartosc)) + " s"


def _txt_dostepnosc(wartosc) -> str:
    if wartosc is None:
        return "brak danych"
    return f"{wartosc * 100:.1f}".replace(".", ",") + "%"


def _txt_czas(dt: datetime) -> str:
    return dt.astimezone(WARSAW).strftime("%Y-%m-%d") + " " + _fmt_warsaw(dt)


def render(dane: dict) -> str:
    linie = [
        f"# Raport dzienny {dane['dzien']}",
        "",
        f"Strefa: {dane['strefa']}. Okno: {_txt_czas(dane['od'])} – {_txt_czas(dane['do'])}.",
        "",
        "## Dostępność i awarie",
        "",
        "Źródło: awarie_sieci.csv. Składniki to sieć oraz dns, api i http z tego pliku.",
        "Brak pliku albo brak obserwacji zostaje brakiem danych, a nie zerem.",
        "",
        "| Składnik | Czas OK | Czas awarii | Liczba awarii | Dostępność | Czas nieznany |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    nazwy = {"siec": "sieć", "dns": "dns", "api": "api", "http": "http"}
    for klucz in SKLADNIKI:
        wiersz = dane["skladniki"][klucz]
        linie.append(
            "| "
            + " | ".join((
                nazwy[klucz],
                _txt_sekundy(wiersz["czas_ok_s"]),
                _txt_sekundy(wiersz["czas_awarii_s"]),
                _txt_liczba(wiersz["liczba_awarii"]),
                _txt_dostepnosc(wiersz["dostepnosc"]),
                _txt_sekundy(wiersz["czas_nieznany_s"]),
            ))
            + " |"
        )
    linie.extend(["", "### Odcinki awarii sieci", ""])
    odcinki = dane.get("odcinki")
    if odcinki is None:
        linie.append("brak danych")
    elif not odcinki:
        linie.append("Nie było awarii w tym oknie.")
    else:
        for odcinek in odcinki:
            linie.append(
                f"- {_fmt_warsaw(odcinek['od'])}–{_fmt_warsaw(odcinek['do'])} "
                f"({_txt_liczba(odcinek['sekundy'])} s), "
                f"dns {odcinek['dns']}, api {odcinek['api']}, http {odcinek['http']}, "
                f"błąd: {odcinek['blad']}"
            )
    linie.extend([
        "",
        "## Alerty sieci",
        "",
        "Liczba wejść w AWARIA rozpoczętych tego dnia: " + _txt_liczba(dane.get("alerty_sieci")) + ".",
        "Awaria zaczęta poprzedniego dnia wchodzi w czas awarii, a alert zostaje przy dniu rozpoczęcia.",
        "",
        "## Rozjazdy cen",
        "",
        "Liczba zdarzeń: " + _txt_liczba(dane.get("rozjazdy")) + ".",
        "Źródło: rozjazdy.csv.",
        "",
        "## Wnioski badacza strategii",
        "",
        dane["wnioski"] if dane.get("wnioski") else "brak danych",
        "",
    ])
    return "\n".join(linie)


def tresc_raportu(dzien: date, teraz: datetime | None = None) -> str:
    return render(zbierz(dzien, teraz=teraz))


def zapisz_raport(dzien: date, teraz: datetime | None = None) -> Path:
    katalog = katalog_historia()
    katalog.mkdir(parents=True, exist_ok=True)
    sciezka = katalog / f"raport_{dzien.isoformat()}.md"
    sciezka.write_text(tresc_raportu(dzien, teraz=teraz), encoding="utf-8")
    return sciezka


def odpowiedz_http(query: str, teraz: datetime | None = None) -> tuple[int, str, str]:
    from urllib.parse import parse_qs
    import json

    parametry = parse_qs(query, keep_blank_values=True)
    if "dzien" not in parametry:
        dzien = dzien_warszawa(teraz)
    else:
        surowe = parametry["dzien"][0] if parametry["dzien"] else ""
        try:
            dzien = parsuj_dzien(surowe)
        except ValueError:
            body = json.dumps(
                {"blad": "Niepoprawna data. Oczekiwano YYYY-MM-DD."},
                ensure_ascii=False,
            )
            return 400, "application/json; charset=utf-8", body
    try:
        tresc = tresc_raportu(dzien, teraz=teraz)
    except Exception:
        body = json.dumps(
            {"blad": "Nie udało się zbudować raportu."},
            ensure_ascii=False,
        )
        return 500, "application/json; charset=utf-8", body
    return 200, "text/markdown; charset=utf-8", tresc


def main(argv: list[str] | None = None) -> int:
    argumenty = list(sys.argv[1:] if argv is None else argv)
    if argumenty in (["-h"], ["--help"]):
        print("Użycie: python3 raport_dzienny.py [YYYY-MM-DD]", file=sys.stderr)
        return 0
    if len(argumenty) > 1:
        print("Oczekiwano co najwyżej jednej daty YYYY-MM-DD.", file=sys.stderr)
        return 2
    if not argumenty:
        dzien = dzien_warszawa()
    else:
        try:
            dzien = parsuj_dzien(argumenty[0])
        except ValueError:
            print("Niepoprawna data. Oczekiwano YYYY-MM-DD.", file=sys.stderr)
            return 2
    sciezka = zapisz_raport(dzien)
    print(sciezka)
    return 0
