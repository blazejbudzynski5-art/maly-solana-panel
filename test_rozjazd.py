import csv
import inspect
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import rozjazd
import stanowisko


def _konfig(prog_pct=0.5, min_s=30.0, cooldown_s=900.0, wlaczony=True):
    return {
        "wlaczony": wlaczony,
        "prog_pct": prog_pct,
        "prog": prog_pct / 100.0,
        "min_s": min_s,
        "cooldown_s": cooldown_s,
    }


def _ceny(teraz, jup, cex, wiek=0.0, stare=(), blad="", nieudane=False):
    ceny = {}
    for nazwa, cena in zip(("Jupiter", "Binance", "OKX", "Kraken"), (jup, *cex)):
        przesun = 3.0 if nazwa in stare else wiek
        ceny[nazwa] = {
            "cena": cena,
            "pobrano": teraz - przesun,
            "blad": blad if nazwa in stare else "",
            "nieudane": nieudane if nazwa in stare else False,
        }
    return ceny


class TestRozjazd(unittest.TestCase):
    KLUCZE = (
        "PANEL_HISTORIA",
        "PANEL_ROZJAZD_ALERT",
        "PANEL_ROZJAZD_PROG_PCT",
        "PANEL_ROZJAZD_MIN_S",
        "PANEL_ROZJAZD_COOLDOWN_S",
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = {nazwa: os.environ.get(nazwa) for nazwa in self.KLUCZE}
        os.environ["PANEL_HISTORIA"] = self._tmp.name
        for nazwa in self.KLUCZE[1:]:
            os.environ.pop(nazwa, None)
        self._cache = {
            nazwa: stanowisko._cache.get(nazwa)
            for nazwa in ("Jupiter", "Binance", "OKX", "Kraken", "CoinGecko")
        }
        rozjazd.reset_stan()

    def tearDown(self):
        rozjazd.zaczekaj(2)
        rozjazd.reset_stan()
        for nazwa, wartosc in self._cache.items():
            if wartosc is None:
                stanowisko._cache.pop(nazwa, None)
            else:
                stanowisko._cache[nazwa] = wartosc
        for nazwa, wartosc in self._env.items():
            if wartosc is None:
                os.environ.pop(nazwa, None)
            else:
                os.environ[nazwa] = wartosc
        self._tmp.cleanup()

    def _stan(self, od=None, ostatni=None):
        return {"od": od, "ostatni_alert": ostatni}

    def test_walidacja_i_domyslne(self):
        self.assertFalse(rozjazd.alert_wlaczony())
        self.assertEqual(rozjazd.odczytaj_dodatnia("PANEL_ROZJAZD_PROG_PCT", 0.5), 0.5)
        os.environ["PANEL_ROZJAZD_PROG_PCT"] = "   "
        os.environ["PANEL_ROZJAZD_MIN_S"] = ""
        os.environ["PANEL_ROZJAZD_COOLDOWN_S"] = "  "
        konfig = rozjazd.wczytaj_konfiguracje()
        self.assertFalse(konfig["wlaczony"])
        self.assertEqual(konfig["prog_pct"], 0.5)
        self.assertAlmostEqual(konfig["prog"], 0.005)
        self.assertEqual(konfig["min_s"], 30.0)
        self.assertEqual(konfig["cooldown_s"], 900.0)
        os.environ["PANEL_ROZJAZD_ALERT"] = " 1 "
        os.environ["PANEL_ROZJAZD_PROG_PCT"] = "0,5"
        os.environ["PANEL_ROZJAZD_MIN_S"] = "30"
        os.environ["PANEL_ROZJAZD_COOLDOWN_S"] = "900"
        wlaczone = rozjazd.wczytaj_konfiguracje()
        self.assertTrue(wlaczone["wlaczony"])
        self.assertAlmostEqual(wlaczone["prog"], 0.005)
        for nazwa, zly in (
            ("PANEL_ROZJAZD_PROG_PCT", "0"),
            ("PANEL_ROZJAZD_PROG_PCT", "-1"),
            ("PANEL_ROZJAZD_PROG_PCT", "inf"),
            ("PANEL_ROZJAZD_PROG_PCT", "nan"),
            ("PANEL_ROZJAZD_MIN_S", "abc"),
            ("PANEL_ROZJAZD_MIN_S", "1e309"),
            ("PANEL_ROZJAZD_COOLDOWN_S", "-5"),
            ("PANEL_ROZJAZD_COOLDOWN_S", "0.0"),
        ):
            os.environ[nazwa] = zly
            with self.assertRaises(ValueError):
                rozjazd.wczytaj_konfiguracje()
            os.environ[nazwa] = "1"
        os.environ["PANEL_ROZJAZD_ALERT"] = "0"
        self.assertFalse(rozjazd.wczytaj_konfiguracje()["wlaczony"])
        os.environ["PANEL_ROZJAZD_ALERT"] = "true"
        self.assertFalse(rozjazd.alert_wlaczony())

    def test_prog_czas_cisza_i_nie_swieze(self):
        konfig = _konfig()
        teraz = 10_000.0
        ceny = _ceny(teraz, 101.0, (100.0, 100.0, 100.0))
        stan = self._stan()
        wynik = rozjazd.krok(stan, ceny, teraz, konfig)
        self.assertIsNone(wynik["alert"])
        self.assertEqual(wynik["stan"]["od"], teraz)
        self.assertIsNone(stan["od"])

        wynik = rozjazd.krok(wynik["stan"], _ceny(teraz + 29.999, 101.0, (100.0, 100.0, 100.0)), teraz + 29.999, konfig)
        self.assertIsNone(wynik["alert"])
        self.assertEqual(wynik["stan"]["od"], teraz)

        wynik = rozjazd.krok(wynik["stan"], _ceny(teraz + 30, 101.0, (100.0, 100.0, 100.0)), teraz + 30, konfig)
        self.assertIsNotNone(wynik["alert"])
        self.assertAlmostEqual(wynik["alert"]["mediana"], 100.0)
        self.assertAlmostEqual(wynik["alert"]["rozjazd"], 0.01)
        self.assertAlmostEqual(wynik["alert"]["trwanie_s"], 30.0)
        self.assertEqual(wynik["stan"]["ostatni_alert"], teraz + 30)

        wynik = rozjazd.krok(wynik["stan"], _ceny(teraz + 929.999, 101.0, (100.0, 100.0, 100.0)), teraz + 929.999, konfig)
        self.assertIsNone(wynik["alert"])
        wynik = rozjazd.krok(wynik["stan"], _ceny(teraz + 930, 101.0, (100.0, 100.0, 100.0)), teraz + 930, konfig)
        self.assertIsNotNone(wynik["alert"])
        self.assertEqual(wynik["stan"]["ostatni_alert"], teraz + 930)

        rowno = _ceny(teraz, 100.5, (100.0, 100.0, 100.0))
        na_progu = rozjazd.krok(self._stan(od=teraz - 100), rowno, teraz, konfig)
        self.assertIsNone(na_progu["alert"])
        self.assertIsNone(na_progu["stan"]["od"])

        ponizej = rozjazd.krok(self._stan(od=teraz - 100), _ceny(teraz, 100.4, (100.0, 100.0, 100.0)), teraz, konfig)
        self.assertIsNone(ponizej["alert"])
        self.assertIsNone(ponizej["stan"]["od"])

        wylaczone = rozjazd.krok(self._stan(od=teraz - 100), ceny, teraz, _konfig(wlaczony=False))
        self.assertIsNone(wylaczone["alert"])
        self.assertIsNone(wylaczone["stan"]["od"])

    def test_nie_swieze_nie_uruchamia_i_zrywa_serie(self):
        konfig = _konfig()
        teraz = 8_000.0
        stan = self._stan(od=teraz - 100)
        for stare in ("Jupiter", "Binance", "OKX", "Kraken"):
            wynik = rozjazd.krok(
                stan,
                _ceny(teraz, 110.0, (100.0, 100.0, 100.0), stare=(stare,)),
                teraz,
                konfig,
            )
            self.assertIsNone(wynik["alert"])
            self.assertIsNone(wynik["stan"]["od"])
        z_bledem = _ceny(teraz, 110.0, (100.0, 100.0, 100.0))
        z_bledem["OKX"] = {
            "cena": 100.0,
            "pobrano": teraz,
            "blad": "HTTP 500",
            "nieudane": True,
        }
        wynik = rozjazd.krok(stan, z_bledem, teraz, konfig)
        self.assertIsNone(wynik["alert"])
        self.assertIsNone(wynik["stan"]["od"])

        seria = self._stan()
        seria = rozjazd.krok(seria, _ceny(teraz, 101.0, (100.0, 100.0, 100.0)), teraz, konfig)["stan"]
        seria = rozjazd.krok(
            seria,
            _ceny(teraz + 10, 101.0, (100.0, 100.0, 100.0), stare=("Kraken",)),
            teraz + 10,
            konfig,
        )["stan"]
        self.assertIsNone(seria["od"])
        seria = rozjazd.krok(seria, _ceny(teraz + 11, 101.0, (100.0, 100.0, 100.0)), teraz + 11, konfig)["stan"]
        przed = rozjazd.krok(seria, _ceny(teraz + 40.9, 101.0, (100.0, 100.0, 100.0)), teraz + 40.9, konfig)
        self.assertIsNone(przed["alert"])
        po = rozjazd.krok(przed["stan"], _ceny(teraz + 41, 101.0, (100.0, 100.0, 100.0)), teraz + 41, konfig)
        self.assertIsNotNone(po["alert"])

        na_granicy = _ceny(teraz, 110.0, (100.0, 100.0, 100.0), wiek=2.5)
        self.assertIsNotNone(
            rozjazd.krok(self._stan(od=teraz - 30), na_granicy, teraz, konfig)["alert"]
        )
        za_granica = _ceny(teraz, 110.0, (100.0, 100.0, 100.0), wiek=2.501)
        self.assertIsNone(
            rozjazd.krok(self._stan(od=teraz - 100), za_granica, teraz, konfig)["alert"]
        )

    def test_mediana_bez_coingecko(self):
        teraz = 3_000.0
        ceny = _ceny(teraz, 102.6, (100.0, 102.0, 104.0))
        ceny["CoinGecko"] = {
            "cena": 200.0,
            "pobrano": teraz,
            "blad": "",
            "nieudane": False,
        }
        wynik = rozjazd.krok(self._stan(od=teraz - 30), ceny, teraz, _konfig())
        self.assertIsNotNone(wynik["alert"])
        self.assertAlmostEqual(wynik["alert"]["mediana"], 102.0)
        self.assertGreater(wynik["alert"]["rozjazd"], 0.005)

    def test_wysylka_nie_blokuje_a_blad_telegramu_zostaje_w_tle(self):
        teraz = 60_000.0
        for nazwa, cena in zip(("Jupiter", "Binance", "OKX", "Kraken"), (110.0, 100.0, 100.0, 100.0)):
            stanowisko._cache[nazwa] = {
                "cena": cena,
                "pobrano": teraz,
                "blad": "",
                "nieudane": False,
            }
        rozjazd._stan["od"] = teraz - 30
        rozjazd._stan["ostatni_alert"] = None
        os.environ["PANEL_ROZJAZD_ALERT"] = "1"
        licznik = {"n": 0}

        def wolne(tekst):
            licznik["n"] += 1
            self.assertIn("Jupiter", tekst)
            self.assertNotIn("COINGECKO_API_KEY", tekst)
            time.sleep(0.6)
            raise TimeoutError("siec")

        start = time.monotonic()
        rozjazd.po_porownaniu(teraz=teraz, wyslij=wolne)
        self.assertLess(time.monotonic() - start, 0.2)
        rozjazd.po_porownaniu(teraz=teraz + 0.4, wyslij=wolne)
        rozjazd.zaczekaj(2)
        self.assertEqual(licznik["n"], 1)
        plik = Path(self._tmp.name) / "rozjazdy.csv"
        with plik.open(encoding="utf-8", newline="") as handle:
            wiersze = list(csv.DictReader(handle))
        self.assertEqual(len(wiersze), 1)
        self.assertEqual(set(wiersze[0]), set(rozjazd.POLA))
        self.assertAlmostEqual(float(wiersze[0]["mediana"]), 100.0)
        self.assertAlmostEqual(float(wiersze[0]["jupiter"]), 110.0)

        def cisza(tekst):
            licznik["n"] += 1
            return False

        rozjazd.po_porownaniu(teraz=teraz + 1, wyslij=cisza)
        rozjazd.zaczekaj(1)
        self.assertEqual(licznik["n"], 1)

    def test_wylaczony_i_zla_konfiguracja_nic_nie_wysylaja(self):
        teraz = 70_000.0
        for nazwa, cena in zip(("Jupiter", "Binance", "OKX", "Kraken"), (110.0, 100.0, 100.0, 100.0)):
            stanowisko._cache[nazwa] = {
                "cena": cena,
                "pobrano": teraz,
                "blad": "",
                "nieudane": False,
            }
        rozjazd._stan["od"] = teraz - 100
        wywolania = []
        rozjazd.po_porownaniu(teraz=teraz, wyslij=wywolania.append)
        self.assertEqual(wywolania, [])
        self.assertIsNone(rozjazd._stan["od"])
        self.assertFalse((Path(self._tmp.name) / "rozjazdy.csv").exists())

        os.environ["PANEL_ROZJAZD_ALERT"] = "1"
        os.environ["PANEL_ROZJAZD_PROG_PCT"] = "nie"
        rozjazd._stan["od"] = teraz - 100
        rozjazd.po_porownaniu(teraz=teraz, wyslij=wywolania.append)
        self.assertEqual(wywolania, [])
        self.assertFalse((Path(self._tmp.name) / "rozjazdy.csv").exists())

    def test_awaria_nadawcy_nie_przerywa_zapisu(self):
        alert = {
            "czas": datetime.now(timezone.utc),
            "jupiter": 110.0,
            "binance": 100.0,
            "okx": 100.0,
            "kraken": 100.0,
            "mediana": 100.0,
            "rozjazd": 0.1,
            "prog": 0.005,
            "trwanie_s": 30.0,
        }

        def wybuch(tekst):
            raise OSError("network down")

        rozjazd._dostarcz(alert, wybuch)
        self.assertTrue((Path(self._tmp.name) / "rozjazdy.csv").is_file())

    def test_petla_porownania_nie_woła_telegramu(self):
        petla = inspect.getsource(stanowisko._petla_cen)
        cykl = inspect.getsource(stanowisko._cykl_cen)
        self.assertIn("_sprawdz_rozjazd", petla)
        self.assertIn("execution_trader", petla)
        self.assertNotIn("_send_telegram", petla)
        self.assertNotIn("urlopen", petla)
        self.assertNotIn("_sprawdz_rozjazd", cykl)
        self.assertNotIn("_send_telegram", cykl)
        self.assertNotIn("urlopen", cykl)

        def boom(*args, **kwargs):
            raise RuntimeError("telegram")

        oryginal = rozjazd.po_porownaniu
        rozjazd.po_porownaniu = boom
        try:
            stanowisko._sprawdz_rozjazd()
        finally:
            rozjazd.po_porownaniu = oryginal


if __name__ == "__main__":
    unittest.main()
