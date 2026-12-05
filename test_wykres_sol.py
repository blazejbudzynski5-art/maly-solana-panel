#!/usr/bin/env python3
"""Wykres OHLCV SOL. Bez sieci i bez pliku .env."""

import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path

import stanowisko
import wykres_sol
from wykres_sol import (
    LIMIT,
    PULA,
    SOL_MINT,
    USDC_MINT,
    odczyt,
    pamiec_s,
    parsuj_ohlcv,
    url_ohlcv,
    wyczysc_pamiec,
)
from zaufanie_ceny import PULA_SOL_USDC

CZAS = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
KLUCZ = "klucz-testowy-wykres-sol"


def _lista():
    # Najnowsza pierwsza, jak w API. Jedna zła świeca odpada.
    return [
        [1_700_000_300, 101.0, 102.0, 100.0, 101.5, 10.0],
        [1_700_000_000, 99.0, 100.0, 98.0, 99.5, 8.0],
        ["zla", 1, 1, 1, 1, 1],
        [1_700_000_600, 101.5, 103.0, 101.0, 102.0, 12.0],
    ]


def _payload(lista=None, base=SOL_MINT, quote=USDC_MINT):
    return {
        "data": {
            "id": "req",
            "type": "ohlcv_request_response",
            "attributes": {"ohlcv_list": _lista() if lista is None else lista},
        },
        "meta": {
            "base": {"address": base, "symbol": "SOL"},
            "quote": {"address": quote, "symbol": "USDC"},
        },
    }


def _otwieracz(url, timeout, naglowki, payload=None, kod=200):
    tresc = json.dumps(payload if payload is not None else _payload()).encode("utf-8")
    return kod, tresc


class ParserTest(unittest.TestCase):
    def test_adres_puli_jest_ten_sam_co_w_zaufaniu(self):
        self.assertEqual(PULA, PULA_SOL_USDC)
        self.assertNotIn(SOL_MINT, url_ohlcv())
        self.assertIn("/ohlcv/minute?", url_ohlcv())
        self.assertIn("aggregate=5", url_ohlcv())
        self.assertIn("token=base", url_ohlcv())
        self.assertNotIn("x-cg", url_ohlcv())

    def test_sortuje_i_liczy_zmiane(self):
        wynik = parsuj_ohlcv(_payload())
        czasy = [item["t"] for item in wynik["swiece"]]
        self.assertEqual(czasy, [1_700_000_000, 1_700_000_300, 1_700_000_600])
        self.assertAlmostEqual(wynik["zmiana_okna"], (102.0 - 99.5) / 99.5)
        self.assertAlmostEqual(wynik["min_okna"], 98.0)
        self.assertAlmostEqual(wynik["max_okna"], 103.0)
        self.assertAlmostEqual(wynik["ostatnia"], 102.0)

    def test_odrzuca_inny_token_i_za_malo_swiec(self):
        with self.assertRaises(ValueError):
            parsuj_ohlcv(_payload(base=USDC_MINT))
        with self.assertRaises(ValueError):
            parsuj_ohlcv({"data": {"type": "pool"}})
        with self.assertRaises(ValueError):
            parsuj_ohlcv(_payload(lista=[[1_700_000_000, 1, 1, 1, 1, 1]]))

    def test_ucina_do_limitu_najnowszych(self):
        lista = [
            [1_700_000_000 + i * 300, 10.0, 11.0, 9.0, 10.0 + i, 1.0]
            for i in range(LIMIT + 5)
        ]
        wynik = parsuj_ohlcv(_payload(lista=lista))
        self.assertEqual(len(wynik["swiece"]), LIMIT)
        self.assertEqual(wynik["swiece"][0]["t"], 1_700_000_000 + 5 * 300)


class OdczytTest(unittest.TestCase):
    def setUp(self):
        self._env = {
            "COINGECKO_API_KEY": os.environ.get("COINGECKO_API_KEY"),
            "COINGECKO_DEMO": os.environ.get("COINGECKO_DEMO"),
            "COINGECKO_INTERWAL_S": os.environ.get("COINGECKO_INTERWAL_S"),
        }
        os.environ["COINGECKO_API_KEY"] = KLUCZ
        os.environ["COINGECKO_DEMO"] = "0"
        os.environ["COINGECKO_INTERWAL_S"] = "1.5"
        wyczysc_pamiec()
        self.wywolania = []

    def tearDown(self):
        wyczysc_pamiec()
        for nazwa, wartosc in self._env.items():
            if wartosc is None:
                os.environ.pop(nazwa, None)
            else:
                os.environ[nazwa] = wartosc

    def _otwieracz(self, url, timeout, naglowki, payload=None, kod=200):
        self.wywolania.append((url, dict(naglowki), timeout, kod))
        return _otwieracz(url, timeout, naglowki, payload=payload, kod=kod)

    def test_pamiec_nie_schodzi_ponizej_600s(self):
        self.assertGreaterEqual(pamiec_s(), 600.0)
        os.environ["COINGECKO_INTERWAL_S"] = "600"
        self.assertEqual(pamiec_s(), 600.0)
        os.environ["COINGECKO_INTERWAL_S"] = "900"
        self.assertEqual(pamiec_s(), 900.0)

    def test_brak_klucza_nie_wola_sieci(self):
        os.environ.pop("COINGECKO_API_KEY", None)

        def otwieracz(*_args, **_kwargs):
            self.fail("sieć przy braku klucza")

        wynik = odczyt(teraz=1, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(wynik["blad"], "niedostępne")
        self.assertEqual(wynik["swiece"], [])
        self.assertEqual(wynik["atrybucja"], "Data by Coingecko API")
        self.assertEqual(wynik["wyslano_on_chain"], "nie")
        self.assertTrue(wynik["dry_run"])

    def test_cache_i_awaria_zostawia_swiece(self):
        przed = stanowisko._liczniki.get("coingecko_zapytania", 0)

        def otwieracz(url, timeout, naglowki):
            return self._otwieracz(url, timeout, naglowki)

        pierwszy = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(len(pierwszy["swiece"]), 3)
        self.assertFalse(pierwszy["z_cache"])
        self.assertEqual(self.wywolania[0][1].get(stanowisko.COINGECKO_NAGLOWEK_PRO), KLUCZ)
        self.assertNotIn(KLUCZ, self.wywolania[0][0])
        drugi = odczyt(teraz=20, czas=CZAS, otwieracz=otwieracz)
        self.assertTrue(drugi["z_cache"])
        self.assertEqual(len(self.wywolania), 1)

        def awaria(url, timeout, naglowki):
            self.wywolania.append((url, {}, timeout, 500))
            return 500, b""

        trzeci = odczyt(teraz=10 + pamiec_s() + 1, czas=CZAS, otwieracz=awaria)
        self.assertEqual(len(trzeci["swiece"]), 3)
        self.assertTrue(trzeci["nieaktualne"])
        self.assertIn("HTTP 500", trzeci["blad"])
        self.assertNotIn(KLUCZ, json.dumps(trzeci))
        czwarty = odczyt(teraz=10 + pamiec_s() + 2, czas=CZAS, otwieracz=awaria)
        self.assertEqual(len(self.wywolania), 2)
        self.assertEqual(len(czwarty["swiece"]), 3)
        self.assertEqual(stanowisko._liczniki.get("coingecko_zapytania", 0), przed)

    def test_demo_uzywa_naglowka_demo(self):
        os.environ["COINGECKO_DEMO"] = "1"

        def otwieracz(url, timeout, naglowki):
            return self._otwieracz(url, timeout, naglowki)

        odczyt(teraz=1, czas=CZAS, otwieracz=otwieracz)
        self.assertTrue(self.wywolania[0][0].startswith("https://api.coingecko.com/api/v3/"))
        self.assertEqual(self.wywolania[0][1].get(stanowisko.COINGECKO_NAGLOWEK_DEMO), KLUCZ)
        self.assertNotIn(stanowisko.COINGECKO_NAGLOWEK_PRO, self.wywolania[0][1])

    def test_html_ma_wykres_i_atrybucje(self):
        panel = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn('id="rynek"', panel)
        self.assertIn('id="wykres-sol"', panel)
        self.assertIn('id="wykres-atrybucja">Data by Coingecko API', panel)
        self.assertIn("/api/wykres-sol", panel)
        self.assertIn("DRY_RUN", panel)
        self.assertNotIn(KLUCZ, panel)
        self.assertNotIn(KLUCZ, Path(wykres_sol.__file__).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
