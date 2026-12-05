import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen
from zoneinfo import ZoneInfo

import app
import network_history
import raport


WARSAW = ZoneInfo("Europe/Warsaw")
SEKR = "cgk-TEST-raport-TOKEN"


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


class TestRaport(unittest.TestCase):
    KLUCZE = (
        "PANEL_HISTORIA",
        "COINGECKO_API_KEY",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = {nazwa: os.environ.get(nazwa) for nazwa in self.KLUCZE}
        os.environ["PANEL_HISTORIA"] = self._tmp.name
        for nazwa in self.KLUCZE[1:]:
            os.environ.pop(nazwa, None)
        self._httpd = None
        self._watek = None

    def tearDown(self):
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        if self._watek is not None:
            self._watek.join(timeout=2)
        for nazwa, wartosc in self._env.items():
            if wartosc is None:
                os.environ.pop(nazwa, None)
            else:
                os.environ[nazwa] = wartosc
        self._tmp.cleanup()

    def _zapisz(self, nazwa, wiersze, pola):
        sciezka = Path(self._tmp.name) / nazwa
        linie = [",".join(pola)]
        for wiersz in wiersze:
            linie.append(",".join(str(wiersz.get(pole, "")) for pole in pola))
        sciezka.write_text("\n".join(linie) + "\n", encoding="utf-8")
        return sciezka

    def _teraz(self):
        return datetime(2026, 1, 20, 8, 0, tzinfo=WARSAW)

    def test_data_odrzuca_zly_kalendarz(self):
        self.assertEqual(raport.parsuj_dzien(" 2026-01-15 "), date(2026, 1, 15))
        self.assertEqual(raport.parsuj_dzien("2024-02-29"), date(2024, 2, 29))
        for zly in (
            "",
            "2026-02-31",
            "2025-02-29",
            "2026-13-01",
            "2026-00-10",
            "2026-1-15",
            "15-01-2026",
            "2026/01/15",
            "2026-01-15T00:00:00",
            "../2026-01-15",
            "2026-01-15;rm",
        ):
            with self.assertRaises(ValueError):
                raport.parsuj_dzien(zly)

    def test_dzien_warszawa_przechodzi_polnoc(self):
        lato = datetime(2026, 7, 14, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(raport.dzien_warszawa(lato), date(2026, 7, 15))
        przed = datetime(2026, 7, 14, 21, 30, tzinfo=timezone.utc)
        self.assertEqual(raport.dzien_warszawa(przed), date(2026, 7, 14))
        zima = datetime(2026, 1, 14, 23, 30, tzinfo=timezone.utc)
        self.assertEqual(raport.dzien_warszawa(zima), date(2026, 1, 15))

    def test_brak_pliku_nie_jest_zerem_a_znany_dzien_bez_awarii_jest(self):
        teraz = self._teraz()
        puste = raport.zbierz(date(2026, 1, 15), teraz=teraz)
        self.assertIsNone(puste["alerty_sieci"])
        self.assertIsNone(puste["rozjazdy"])
        self.assertIsNone(puste["skladniki"]["siec"]["liczba_awarii"])
        self.assertIsNone(puste["skladniki"]["dns"]["czas_awarii_s"])
        self.assertIsNone(puste["wnioski"])
        tresc = raport.render(puste)
        self.assertIn("| sieć | brak danych | brak danych | brak danych | brak danych | brak danych | brak danych |", tresc)
        self.assertIn("Liczba zdarzeń: brak danych", tresc)
        self.assertIn("Liczba wejść w AWARIA rozpoczętych tego dnia: brak danych", tresc)
        self.assertIn("## Wnioski badacza strategii\n\nbrak danych", tresc)
        self.assertNotIn("Liczba zdarzeń: 0", tresc)

        self._zapisz(
            "awarie_sieci.csv",
            [{
                "czas_utc": _iso(datetime(2026, 11, 1, 0, 0, tzinfo=WARSAW)),
                "stan": "OK",
                "dns": "OK",
                "api": "OK",
                "http": "200",
                "blad": "",
            }],
            ["czas_utc", "stan", "dns", "api", "http", "blad"],
        )
        cicho = raport.zbierz(date(2026, 12, 4), teraz=datetime(2026, 12, 5, 8, 0, tzinfo=WARSAW))
        siec = cicho["skladniki"]["siec"]
        self.assertIsNone(siec["czas_ok_s"])
        self.assertIsNone(siec["czas_awarii_s"])
        self.assertIsNone(siec["dostepnosc"])
        self.assertIsNone(siec["liczba_awarii"])
        self.assertAlmostEqual(siec["pokrycie"], 0.0)
        self.assertAlmostEqual(siec["czas_nieznany_s"], 86400.0)
        self.assertEqual(cicho["alerty_sieci"], 0)
        self.assertIsNone(cicho["rozjazdy"])
        tekst = raport.render(cicho)
        self.assertIn("Okno: 2026-12-04 00:00:00 – 2026-12-05 00:00:00", tekst)
        self.assertIn("Pokrycie", tekst)
        self.assertIn("0,0%", tekst)
        self.assertNotIn("100,0%", tekst)
        self.assertIn("Liczba zdarzeń: brak danych", tekst)

    def test_awaria_skladnikow_alert_i_rozjazdy(self):
        teraz = self._teraz()
        self._zapisz(
            "awarie_sieci.csv",
            [
                {
                    "czas_utc": _iso(datetime(2026, 1, 14, 23, 0, tzinfo=WARSAW)),
                    "stan": "AWARIA",
                    "dns": "BRAK",
                    "api": "OK",
                    "http": "",
                    "blad": "DNS: gaierror",
                },
                {
                    "czas_utc": _iso(datetime(2026, 1, 15, 1, 0, tzinfo=WARSAW)),
                    "stan": "OK",
                    "dns": "OK",
                    "api": "OK",
                    "http": "200",
                    "blad": "",
                },
                {
                    "czas_utc": _iso(datetime(2026, 1, 15, 11, 0, tzinfo=WARSAW)),
                    "stan": "AWARIA",
                    "dns": "OK",
                    "api": "BLAD",
                    "http": "500",
                    "blad": "HTTP 500",
                },
                {
                    "czas_utc": _iso(datetime(2026, 1, 15, 11, 30, tzinfo=WARSAW)),
                    "stan": "OK",
                    "dns": "OK",
                    "api": "OK",
                    "http": "200",
                    "blad": "",
                },
            ],
            ["czas_utc", "stan", "dns", "api", "http", "blad"],
        )
        self._zapisz(
            "rozjazdy.csv",
            [
                {"czas_utc": _iso(datetime(2026, 1, 15, 12, 0, tzinfo=WARSAW))},
                {"czas_utc": _iso(datetime(2026, 1, 15, 18, 0, tzinfo=WARSAW))},
                {"czas_utc": _iso(datetime(2026, 1, 16, 1, 0, tzinfo=WARSAW))},
            ],
            ["czas_utc", "jupiter"],
        )
        dane = raport.zbierz(date(2026, 1, 15), teraz=teraz)
        siec = dane["skladniki"]["siec"]
        waznosc = network_history.WAZNOSC_OBSERWACJI_S
        self.assertAlmostEqual(siec["czas_awarii_s"], waznosc)
        self.assertAlmostEqual(siec["czas_ok_s"], 2 * waznosc)
        self.assertAlmostEqual(siec["czas_nieznany_s"], 86400.0 - 3 * waznosc)
        self.assertEqual(siec["liczba_awarii"], 1)
        self.assertEqual(dane["alerty_sieci"], 1)
        self.assertLess(siec["pokrycie"], 0.01)
        dns = dane["skladniki"]["dns"]
        self.assertAlmostEqual(dns["czas_awarii_s"], 0.0)
        self.assertEqual(dns["liczba_awarii"], 0)
        api = dane["skladniki"]["api"]
        self.assertAlmostEqual(api["czas_awarii_s"], waznosc)
        self.assertEqual(api["liczba_awarii"], 1)
        http = dane["skladniki"]["http"]
        self.assertAlmostEqual(http["czas_awarii_s"], waznosc)
        self.assertGreater(http["czas_nieznany_s"], 0)
        self.assertEqual(dane["rozjazdy"], 2)
        self.assertAlmostEqual(
            siec["czas_ok_s"] + siec["czas_awarii_s"] + siec["czas_nieznany_s"],
            86400.0,
        )
        tekst = raport.render(dane)
        self.assertIn("11:00:00–11:01:00", tekst)
        self.assertNotIn("11:00:00–11:30:00", tekst)
        self.assertNotIn("10:00:00–10:30:00", tekst)
        self.assertIn("http 500", tekst)
        self.assertIn("Liczba zdarzeń: 2", tekst)
        self.assertIn("Liczba wejść w AWARIA rozpoczętych tego dnia: 1.", tekst)
        self.assertIn("ważna 60 s", tekst)

    def test_granica_warszawy_latem_nie_liczy_dnia_utc(self):
        start = datetime(2026, 7, 15, 0, 30, tzinfo=WARSAW)
        koniec = datetime(2026, 7, 15, 0, 40, tzinfo=WARSAW)
        self.assertEqual(start.astimezone(timezone.utc).date(), date(2026, 7, 14))
        self._zapisz(
            "awarie_sieci.csv",
            [
                {
                    "czas_utc": _iso(start),
                    "stan": "AWARIA",
                    "dns": "BRAK",
                    "api": "OK",
                    "http": "200",
                    "blad": "DNS",
                },
                {
                    "czas_utc": _iso(koniec),
                    "stan": "OK",
                    "dns": "OK",
                    "api": "OK",
                    "http": "200",
                    "blad": "",
                },
            ],
            ["czas_utc", "stan", "dns", "api", "http", "blad"],
        )
        teraz = datetime(2026, 7, 20, 12, 0, tzinfo=WARSAW)
        pietnasty = raport.zbierz(date(2026, 7, 15), teraz=teraz)
        czternasty = raport.zbierz(date(2026, 7, 14), teraz=teraz)
        self.assertEqual(pietnasty["alerty_sieci"], 1)
        self.assertIn("00:30:00", raport.render(pietnasty))
        self.assertEqual(czternasty["alerty_sieci"], 0)

    def test_wnioski_brak_danych_i_cenzura(self):
        teraz = self._teraz()
        pusty = Path(self._tmp.name) / "wnioski_badacza_2026-01-15.md"
        pusty.write_text("   \n", encoding="utf-8")
        self.assertIsNone(raport.zbierz(date(2026, 1, 15), teraz=teraz)["wnioski"])
        self.assertIn(
            "## Wnioski badacza strategii\n\nbrak danych",
            raport.tresc_raportu(date(2026, 1, 15), teraz=teraz),
        )
        os.environ["COINGECKO_API_KEY"] = SEKR
        pusty.write_text(f"Rynek był cienki. Klucz {SEKR} nie wchodzi do wniosku.\n", encoding="utf-8")
        self._zapisz(
            "awarie_sieci.csv",
            [{
                "czas_utc": _iso(datetime(2026, 1, 15, 11, 0, tzinfo=WARSAW)),
                "stan": "AWARIA",
                "dns": "BRAK",
                "api": "OK",
                "http": "200",
                "blad": f"HTTP {SEKR}",
            }],
            ["czas_utc", "stan", "dns", "api", "http", "blad"],
        )
        tresc = raport.tresc_raportu(date(2026, 1, 15), teraz=teraz)
        self.assertIn("Rynek był cienki", tresc)
        self.assertNotIn(SEKR, tresc)
        self.assertIn("[redacted]", tresc)
        przyszly = raport.zbierz(date(2026, 2, 1), teraz=teraz)
        self.assertIsNone(przyszly["alerty_sieci"])
        self.assertIsNone(przyszly["rozjazdy"])
        self.assertIn("brak danych", raport.render(przyszly))

    def test_zapis_awarii_idzie_do_katalogu_historii(self):
        przyklad = (
            "czas_utc,stan,dns,api,http,blad\n"
            "2020-01-01T00:00:00+00:00,OK,OK,OK,200,przyklad-uzytkownika\n"
        )
        with tempfile.TemporaryDirectory() as cwd_tmp:
            cwd = Path(cwd_tmp)
            istniejacy = cwd / "historia" / "awarie_sieci.csv"
            istniejacy.parent.mkdir()
            istniejacy.write_text(przyklad, encoding="utf-8")
            poprzedni = os.getcwd()
            os.chdir(cwd)
            try:
                network_history.zapisz_stan({"dns": "OK", "api": "OK", "http": 200, "blad": ""})
                network_history.zapisz_stan({"dns": "BRAK", "api": "BRAK", "http": None, "blad": "DNS"})
                plik = Path(self._tmp.name) / "awarie_sieci.csv"
                self.assertEqual(os.environ["PANEL_HISTORIA"], self._tmp.name)
                self.assertTrue(plik.is_file())
                self.assertNotEqual(plik.resolve(), istniejacy.resolve())
                self.assertEqual(istniejacy.read_text(encoding="utf-8"), przyklad)
                self.assertNotIn("przyklad-uzytkownika", plik.read_text(encoding="utf-8"))
                historia = network_history.pobierz_historie()
                self.assertGreaterEqual(len(historia), 1)
                self.assertIn("AWARIA", {wiersz["stan"] for wiersz in historia})
                self.assertNotIn("przyklad-uzytkownika", {wiersz["blad"] for wiersz in historia})
            finally:
                os.chdir(poprzedni)

    def test_zapisuje_zmiane_skladnika_przy_tej_samej_awarii(self):
        network_history.zapisz_stan({"dns": "BRAK", "api": "OK", "http": 200, "blad": "DNS"})
        network_history.zapisz_stan({"dns": "BRAK", "api": "BLAD", "http": 500, "blad": "API"})
        network_history.zapisz_stan({"dns": "BRAK", "api": "BLAD", "http": 500, "blad": "API"})
        historia = network_history.pobierz_historie()
        self.assertEqual(len(historia), 2)
        self.assertEqual(historia[0]["stan"], "AWARIA")
        self.assertEqual(historia[1]["stan"], "AWARIA")
        self.assertEqual(historia[0]["api"], "OK")
        self.assertEqual(historia[1]["api"], "BLAD")
        self.assertEqual(historia[1]["http"], "500")

    def test_zapisuje_okresowa_obserwacje_tej_samej_sygnatury(self):
        t0 = datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc)
        dane = {"dns": "OK", "api": "OK", "http": 200, "blad": ""}
        network_history.zapisz_stan(dane, teraz=t0)
        network_history.zapisz_stan(
            dane, teraz=t0 + timedelta(seconds=network_history.WAZNOSC_OBSERWACJI_S - 1)
        )
        self.assertEqual(len(network_history.pobierz_historie()), 1)
        network_history.zapisz_stan(
            dane, teraz=t0 + timedelta(seconds=network_history.WAZNOSC_OBSERWACJI_S)
        )
        historia = network_history.pobierz_historie()
        self.assertEqual(len(historia), 2)
        self.assertEqual(historia[0]["stan"], "OK")
        self.assertEqual(historia[1]["stan"], "OK")

    def test_http_i_cli_waliduja_date(self):
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self._watek = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._watek.start()
        port = self._httpd.server_address[1]
        adres = f"http://127.0.0.1:{port}"
        with urlopen(adres + "/raport?dzien=2026-01-15", timeout=3) as odpowiedz:
            self.assertEqual(odpowiedz.status, 200)
            self.assertIn("markdown", odpowiedz.headers.get("Content-Type", ""))
            tresc = odpowiedz.read().decode("utf-8")
        self.assertIn("Raport dzienny 2026-01-15", tresc)
        self.assertIn("brak danych", tresc)
        for zapytanie in ("2026-02-31", "2025-02-29", "", "../etc", "2026-01-15T00:00:00"):
            with self.assertRaises(HTTPError) as zlapany:
                urlopen(adres + "/raport?dzien=" + zapytanie, timeout=3)
            self.assertEqual(zlapany.exception.code, 400)
            body = json.loads(zlapany.exception.read().decode("utf-8"))
            self.assertIn("YYYY-MM-DD", body["blad"])
            self.assertNotIn("Raport dzienny", body["blad"])
        with urlopen(adres + "/raport", timeout=3) as dzisiaj:
            dzis = dzisiaj.read().decode("utf-8")
        self.assertIn(datetime.now(WARSAW).date().isoformat(), dzis)

        skrypt = Path(raport.__file__).with_name("raport_dzienny.py")
        env = os.environ.copy()
        env["PANEL_HISTORIA"] = self._tmp.name
        zly = subprocess.run(
            [sys.executable, str(skrypt), "2026-02-31"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(zly.returncode, 2)
        self.assertFalse(list(Path(self._tmp.name).glob("raport_*.md")))
        self.assertIn("YYYY-MM-DD", zly.stderr)
        dobry = subprocess.run(
            [sys.executable, str(skrypt), "2026-01-15"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(dobry.returncode, 0, dobry.stderr)
        zapisany = Path(self._tmp.name) / "raport_2026-01-15.md"
        self.assertTrue(zapisany.is_file())
        self.assertIn("Europe/Warsaw", zapisany.read_text(encoding="utf-8"))
        self.assertIn(str(zapisany), dobry.stdout)
        self.assertEqual(raport.main(["za-duzo", "argumentow"]), 2)

    def test_awaria_budowy_raportu_daje_500_bez_sekretu(self):
        os.environ["COINGECKO_API_KEY"] = SEKR
        oryginal = raport.tresc_raportu

        def boom(dzien, teraz=None):
            raise RuntimeError(SEKR)

        raport.tresc_raportu = boom
        try:
            kod, _typ, tresc = raport.odpowiedz_http("dzien=2026-01-15")
        finally:
            raport.tresc_raportu = oryginal
        self.assertEqual(kod, 500)
        self.assertNotIn(SEKR, tresc)

    def test_stary_ok_nie_daje_dostepnosci_bez_pokrycia(self):
        self._zapisz(
            "awarie_sieci.csv",
            [{
                "czas_utc": _iso(datetime(2026, 11, 1, 8, 0, tzinfo=WARSAW)),
                "stan": "OK",
                "dns": "OK",
                "api": "OK",
                "http": "200",
                "blad": "",
            }],
            ["czas_utc", "stan", "dns", "api", "http", "blad"],
        )
        dane = raport.zbierz(date(2026, 12, 4), teraz=datetime(2026, 12, 6, 12, 0, tzinfo=WARSAW))
        self.assertAlmostEqual(dane["okno_s"], 86400.0)
        siec = dane["skladniki"]["siec"]
        self.assertAlmostEqual(siec["pokrycie"], 0.0)
        self.assertIsNone(siec["dostepnosc"])
        self.assertIsNone(siec["czas_ok_s"])
        self.assertAlmostEqual(siec["czas_nieznany_s"], 86400.0)
        self.assertIn("nie potwierdza dostępności", raport.render(dane))
        self.assertNotIn("100,0%", raport.render(dane))

    def test_luka_miedzy_ok_i_awaria_nie_jest_pokryciem_4_grudnia(self):
        self._zapisz(
            "awarie_sieci.csv",
            [
                {
                    "czas_utc": _iso(datetime(2026, 11, 1, 0, 0, tzinfo=WARSAW)),
                    "stan": "OK",
                    "dns": "OK",
                    "api": "OK",
                    "http": "200",
                    "blad": "",
                },
                {
                    "czas_utc": _iso(datetime(2026, 12, 5, 0, 0, tzinfo=WARSAW)),
                    "stan": "AWARIA",
                    "dns": "BRAK",
                    "api": "BLAD",
                    "http": "500",
                    "blad": "API",
                },
            ],
            ["czas_utc", "stan", "dns", "api", "http", "blad"],
        )
        dane = raport.zbierz(
            date(2026, 12, 4),
            teraz=datetime(2026, 12, 6, 12, 0, tzinfo=WARSAW),
        )
        self.assertAlmostEqual(dane["okno_s"], 86400.0)
        siec = dane["skladniki"]["siec"]
        self.assertAlmostEqual(siec["pokrycie"], 0.0)
        self.assertIsNone(siec["dostepnosc"])
        self.assertIsNone(siec["czas_ok_s"])
        self.assertIsNone(siec["czas_awarii_s"])
        self.assertAlmostEqual(siec["czas_nieznany_s"], 86400.0)
        tekst = raport.render(dane)
        self.assertNotIn("100,0%", tekst)
        self.assertIn("0,0%", tekst)
        self.assertIn("ważna 60 s", tekst)

    def test_dst_gesto_pokrycie_to_rzeczywiste_sekundy_utc(self):
        teraz = datetime(2026, 11, 1, 12, 0, tzinfo=WARSAW)
        pola = ["czas_utc", "stan", "dns", "api", "http", "blad"]
        wiersze = []
        krok = timedelta(seconds=network_history.WAZNOSC_OBSERWACJI_S)

        def _dopisz(start_lokalny, koniec_lokalny):
            moment = start_lokalny.astimezone(timezone.utc)
            kres = koniec_lokalny.astimezone(timezone.utc)
            while moment < kres:
                wiersze.append({
                    "czas_utc": _iso(moment),
                    "stan": "OK",
                    "dns": "OK",
                    "api": "OK",
                    "http": "200",
                    "blad": "",
                })
                moment += krok

        _dopisz(
            datetime(2026, 3, 29, 0, 0, tzinfo=WARSAW),
            datetime(2026, 3, 30, 0, 0, tzinfo=WARSAW),
        )
        _dopisz(
            datetime(2026, 10, 25, 0, 0, tzinfo=WARSAW),
            datetime(2026, 10, 26, 0, 0, tzinfo=WARSAW),
        )
        self._zapisz("awarie_sieci.csv", wiersze, pola)
        marzec = raport.zbierz(date(2026, 3, 29), teraz=teraz)
        pazdziernik = raport.zbierz(date(2026, 10, 25), teraz=teraz)
        self.assertAlmostEqual(marzec["okno_s"], 82800.0)
        self.assertAlmostEqual(pazdziernik["okno_s"], 90000.0)
        self.assertAlmostEqual(marzec["skladniki"]["siec"]["czas_ok_s"], 82800.0)
        self.assertAlmostEqual(pazdziernik["skladniki"]["siec"]["czas_ok_s"], 90000.0)
        self.assertAlmostEqual(marzec["skladniki"]["siec"]["pokrycie"], 1.0)
        self.assertAlmostEqual(pazdziernik["skladniki"]["siec"]["pokrycie"], 1.0)

    def test_dst_marzec_i_pazdziernik_licza_rzeczywiste_sekundy_utc(self):
        teraz = datetime(2026, 11, 1, 12, 0, tzinfo=WARSAW)
        self._zapisz(
            "awarie_sieci.csv",
            [
                {
                    "czas_utc": _iso(datetime(2026, 3, 28, 12, 0, tzinfo=WARSAW)),
                    "stan": "OK",
                    "dns": "OK",
                    "api": "OK",
                    "http": "200",
                    "blad": "",
                },
                {
                    "czas_utc": _iso(datetime(2026, 3, 30, 12, 0, tzinfo=WARSAW)),
                    "stan": "OK",
                    "dns": "OK",
                    "api": "OK",
                    "http": "200",
                    "blad": "",
                },
                {
                    "czas_utc": _iso(datetime(2026, 10, 24, 12, 0, tzinfo=WARSAW)),
                    "stan": "OK",
                    "dns": "OK",
                    "api": "OK",
                    "http": "200",
                    "blad": "",
                },
                {
                    "czas_utc": _iso(datetime(2026, 10, 26, 12, 0, tzinfo=WARSAW)),
                    "stan": "OK",
                    "dns": "OK",
                    "api": "OK",
                    "http": "200",
                    "blad": "",
                },
            ],
            ["czas_utc", "stan", "dns", "api", "http", "blad"],
        )
        marzec = raport.zbierz(date(2026, 3, 29), teraz=teraz)
        pazdziernik = raport.zbierz(date(2026, 10, 25), teraz=teraz)
        self.assertAlmostEqual(marzec["okno_s"], 82800.0)
        self.assertAlmostEqual(pazdziernik["okno_s"], 90000.0)
        self.assertIsNone(marzec["skladniki"]["siec"]["czas_ok_s"])
        self.assertIsNone(pazdziernik["skladniki"]["siec"]["czas_ok_s"])
        self.assertAlmostEqual(marzec["skladniki"]["siec"]["pokrycie"], 0.0)
        self.assertAlmostEqual(pazdziernik["skladniki"]["siec"]["pokrycie"], 0.0)
        self.assertNotAlmostEqual(marzec["okno_s"], 86400.0)
        self.assertNotAlmostEqual(pazdziernik["okno_s"], 86400.0)
        tresc_m = raport.render(marzec)
        tresc_p = raport.render(pazdziernik)
        self.assertIn("82800,0 s", tresc_m)
        self.assertIn("90000,0 s", tresc_p)
        self.assertNotIn("100,0%", tresc_m)
        self.assertNotIn("100,0%", tresc_p)

    def test_ciagla_awaria_z_zmiana_skladnika_to_jeden_poczatek(self):
        self._zapisz(
            "awarie_sieci.csv",
            [
                {
                    "czas_utc": _iso(datetime(2026, 1, 15, 10, 0, tzinfo=WARSAW)),
                    "stan": "AWARIA",
                    "dns": "BRAK",
                    "api": "OK",
                    "http": "200",
                    "blad": "DNS",
                },
                {
                    "czas_utc": _iso(datetime(2026, 1, 15, 10, 0, 20, tzinfo=WARSAW)),
                    "stan": "AWARIA",
                    "dns": "BRAK",
                    "api": "BLAD",
                    "http": "500",
                    "blad": "API",
                },
                {
                    "czas_utc": _iso(datetime(2026, 1, 15, 10, 0, 40, tzinfo=WARSAW)),
                    "stan": "OK",
                    "dns": "OK",
                    "api": "OK",
                    "http": "200",
                    "blad": "",
                },
            ],
            ["czas_utc", "stan", "dns", "api", "http", "blad"],
        )
        dane = raport.zbierz(date(2026, 1, 15), teraz=self._teraz())
        siec = dane["skladniki"]["siec"]
        self.assertEqual(siec["liczba_awarii"], 1)
        self.assertEqual(dane["alerty_sieci"], 1)
        self.assertAlmostEqual(siec["czas_awarii_s"], 40.0)
        self.assertEqual(len(dane["odcinki"]), 1)
        self.assertEqual(dane["odcinki"][0]["api"], "BLAD")
        tekst = raport.render(dane)
        self.assertIn("Liczba wejść w AWARIA rozpoczętych tego dnia: 1.", tekst)
        self.assertEqual(tekst.count("10:00:00–10:00:40"), 1)


if __name__ == "__main__":
    unittest.main()
