#!/usr/bin/env python3
"""Etykiety wieku i stanu. Bez sieci."""

import os
import time
import unittest

import stanowisko
from widok_zrodel import pola_widoku, tekst_wieku


class TekstWiekuTest(unittest.TestCase):
    def test_brak_i_zegar(self):
        self.assertEqual(tekst_wieku(None), "brak")
        self.assertEqual(tekst_wieku(float("nan")), "brak")
        self.assertEqual(tekst_wieku(-1), "sprawdź zegar")

    def test_sekundy_minuty_godziny(self):
        self.assertEqual(tekst_wieku(0.4), "0,4 s")
        self.assertEqual(tekst_wieku(1.991), "2,0 s")
        self.assertEqual(tekst_wieku(12.2), "12 s")
        self.assertEqual(tekst_wieku(90), "1 min 30 s")
        self.assertEqual(tekst_wieku(600), "10 min")
        self.assertEqual(tekst_wieku(3700), "1 godz. 1 min")
        self.assertEqual(tekst_wieku(7200), "2 godz.")


class PolaWidokuTest(unittest.TestCase):
    def test_swieze_i_nieswieze(self):
        swieze = pola_widoku(
            cena_ok=True,
            blad="",
            aktualne=True,
            referencyjna=False,
            coingecko=False,
            wiek_s=0.4,
            pobrano_utc="2026-12-05T12:00:01+00:00",
        )
        self.assertEqual(swieze["stan_kod"], "swieze")
        self.assertEqual(swieze["stan_opis"], "świeże")
        self.assertEqual(swieze["wiek_tekst"], "0,4 s")
        nie = pola_widoku(
            cena_ok=True,
            blad="",
            aktualne=False,
            referencyjna=False,
            coingecko=False,
            wiek_s=12,
            pobrano_utc=None,
        )
        self.assertEqual(nie["stan_kod"], "nieswieze")
        self.assertEqual(nie["stan_opis"], "nieświeże")
        self.assertIsNone(nie["pobrano_utc"])

    def test_blad_zostawia_cene_i_ucina_szczegol(self):
        wynik = pola_widoku(
            cena_ok=True,
            blad="HTTP 429 " + ("x" * 200),
            aktualne=False,
            referencyjna=False,
            coingecko=False,
            wiek_s=3,
            pobrano_utc="2026-12-05T12:00:00+00:00",
        )
        self.assertEqual(wynik["stan_opis"], "błąd, ostatnia cena")
        self.assertLessEqual(len(wynik["stan_szczegol"]), 160)
        self.assertNotIn("\n", wynik["stan_szczegol"])

    def test_niedostepne_i_odniesienie(self):
        brak = pola_widoku(
            cena_ok=False,
            blad="niedostępne",
            aktualne=False,
            referencyjna=True,
            coingecko=True,
            wiek_s=None,
            pobrano_utc=None,
        )
        self.assertEqual(brak["stan_kod"], "niedostepne")
        self.assertEqual(brak["wiek_tekst"], "brak")
        odniesienie = pola_widoku(
            cena_ok=True,
            blad="",
            aktualne=True,
            referencyjna=True,
            coingecko=True,
            wiek_s=300,
            pobrano_utc="2026-12-05T11:55:00+00:00",
        )
        self.assertEqual(odniesienie["stan_kod"], "odniesienie")
        self.assertEqual(odniesienie["wiek_tekst"], "5 min")
        stare = pola_widoku(
            cena_ok=True,
            blad="",
            aktualne=False,
            referencyjna=True,
            coingecko=True,
            wiek_s=900,
            pobrano_utc=None,
        )
        self.assertEqual(stare["stan_kod"], "nieaktualne")

    def test_sekret_nie_wchodzi_do_opisu(self):
        sekret = "klucz-testowy-widok-zrodel"
        poprzedni = os.environ.get("COINGECKO_API_KEY")
        os.environ["COINGECKO_API_KEY"] = sekret
        try:
            wynik = pola_widoku(
                cena_ok=False,
                blad=f"HTTP 401 {sekret}",
                aktualne=False,
                referencyjna=False,
                coingecko=True,
                wiek_s=None,
                pobrano_utc=None,
            )
        finally:
            if poprzedni is None:
                os.environ.pop("COINGECKO_API_KEY", None)
            else:
                os.environ["COINGECKO_API_KEY"] = poprzedni
        self.assertNotIn(sekret, wynik["stan_szczegol"])
        self.assertIn("[redacted]", wynik["stan_szczegol"])


def _zrodlo(cena, pobrano, blad="", czas="2026-12-05T12:00:00+00:00"):
    return {
        "cena": cena,
        "pobrano": pobrano,
        "blad": blad,
        "nieudane": bool(blad),
        "czas_utc": czas,
        "czas_pobrania_utc": czas,
    }


class OcenRadarWidokTest(unittest.TestCase):
    def setUp(self):
        self._env = {
            "COINGECKO_INTERWAL_S": os.environ.get("COINGECKO_INTERWAL_S"),
            "COINGECKO_REFERENCYJNA": os.environ.get("COINGECKO_REFERENCYJNA"),
            "COINGECKO_DEMO": os.environ.get("COINGECKO_DEMO"),
        }

    def tearDown(self):
        for nazwa, wartosc in self._env.items():
            if wartosc is None:
                os.environ.pop(nazwa, None)
            else:
                os.environ[nazwa] = wartosc

    def test_referencyjne_coingecko_nie_wchodzi_do_mediany(self):
        os.environ["COINGECKO_INTERWAL_S"] = "600"
        os.environ["COINGECKO_REFERENCYJNA"] = "1"
        os.environ["COINGECKO_DEMO"] = "0"
        teraz = 1000.0
        ceny = {
            "Jupiter": _zrodlo(100.0, 999.5),
            "Binance": _zrodlo(101.0, 999.0),
            "OKX": _zrodlo(102.0, 990.0),
            "Kraken": _zrodlo(103.0, 999.2, blad="HTTP 429"),
            "CoinGecko": _zrodlo(110.0, 500.0),
        }
        radar = stanowisko.ocen_radar(ceny, teraz=teraz)
        self.assertFalse(radar["swieze"])
        self.assertIsNone(radar["mediana_cex"])
        jupiter = radar["jupiter_stan_kod"]
        self.assertEqual(jupiter, "swieze")
        self.assertEqual(radar["jupiter_wiek_tekst"], "0,5 s")
        self.assertEqual(radar["jupiter_pobrano_utc"], "2026-12-05T12:00:00+00:00")
        wiersze = {item["zrodlo"]: item for item in radar["zrodla"]}
        self.assertEqual(wiersze["OKX"]["stan_kod"], "nieswieze")
        self.assertEqual(wiersze["OKX"]["wiek_tekst"], "10 s")
        self.assertEqual(wiersze["Kraken"]["stan_opis"], "błąd, ostatnia cena")
        self.assertEqual(wiersze["Kraken"]["cena"], 103.0)
        self.assertEqual(wiersze["CoinGecko"]["stan_kod"], "odniesienie")
        self.assertEqual(wiersze["CoinGecko"]["wiek_tekst"], "8 min 20 s")
        self.assertEqual(wiersze["CoinGecko"]["atrybucja"], "Data by Coingecko API")
        self.assertNotIn("atrybucja", wiersze["Binance"])

    def test_analyst_w_interwale_jest_swiezy_i_w_medianie(self):
        os.environ.pop("COINGECKO_INTERWAL_S", None)
        os.environ.pop("COINGECKO_REFERENCYJNA", None)
        os.environ["COINGECKO_DEMO"] = "0"
        teraz = time.monotonic()
        ceny = {
            "Jupiter": _zrodlo(100.0, teraz - 0.2),
            "Binance": _zrodlo(101.0, teraz - 0.2),
            "OKX": _zrodlo(102.0, teraz - 0.2),
            "Kraken": _zrodlo(103.0, teraz - 0.2),
            "CoinGecko": _zrodlo(104.0, teraz - 1.0),
        }
        radar = stanowisko.ocen_radar(ceny, teraz=teraz)
        self.assertTrue(radar["swieze"])
        self.assertAlmostEqual(radar["mediana_cex"], 102.5)
        wiersz = next(item for item in radar["zrodla"] if item["zrodlo"] == "CoinGecko")
        self.assertEqual(wiersz["stan_kod"], "swieze")
        self.assertFalse(wiersz["referencyjna"])


if __name__ == "__main__":
    unittest.main()
