#!/usr/bin/env python3
"""Offline tests for the SOL/USDC pool trust tab. No network and no .env."""

import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path

import zaufanie_ceny
from zaufanie_ceny import (
    PULA_SOL_USDC,
    SOL_MINT,
    USDC_MINT,
    odczyt,
    parsuj_pule,
    url_puli,
    wyczysc_pamiec,
)

CZAS = datetime(2026, 12, 3, 17, 48, 45, tzinfo=timezone.utc)
KLUCZ = "klucz-testowy-zaufanie"


def _payload(
    *,
    buys=4,
    sells=6,
    cena="67.5",
    cena_quote="0.999",
    plynnosc="17103576.74",
    wolumen="2500.5",
    base=SOL_MINT,
    quote=USDC_MINT,
    typ="pool",
    adres=PULA_SOL_USDC,
    pomin_tx=False,
    pomin_h24=False,
    pomin_buys=False,
    pomin_sells=False,
):
    attributes = {
        "address": adres,
        "name": "SOL / USDC",
        "base_token_price_usd": cena,
        "quote_token_price_usd": cena_quote,
        "reserve_in_usd": plynnosc,
    }
    if wolumen is None:
        attributes["volume_usd"] = {}
    else:
        attributes["volume_usd"] = {"h24": wolumen}
    if not pomin_tx:
        if pomin_h24:
            attributes["transactions"] = {"m5": {"buys": 1, "sells": 1}}
        else:
            h24 = {}
            if not pomin_buys:
                h24["buys"] = buys
            if not pomin_sells:
                h24["sells"] = sells
            attributes["transactions"] = {"h24": h24}
    return {
        "data": {
            "id": "solana_" + str(adres),
            "type": typ,
            "attributes": attributes,
            "relationships": {
                "base_token": {"data": {"id": "solana_" + base, "type": "token"}},
                "quote_token": {"data": {"id": "solana_" + quote, "type": "token"}},
                "dex": {"data": {"id": "orca", "type": "dex"}},
            },
        },
        "included": [
            {
                "id": "solana_" + base,
                "type": "token",
                "attributes": {"address": base, "symbol": "SOL", "name": "Wrapped SOL"},
            },
            {
                "id": "solana_" + quote,
                "type": "token",
                "attributes": {"address": quote, "symbol": "USDC", "name": "USD Coin"},
            },
            {"id": "orca", "type": "dex", "attributes": {"name": "Orca"}},
        ],
    }


class ZaufanieCenyTest(unittest.TestCase):
    def setUp(self):
        self._env = {
            "COINGECKO_API_KEY": os.environ.get("COINGECKO_API_KEY"),
            "COINGECKO_DEMO": os.environ.get("COINGECKO_DEMO"),
        }
        os.environ["COINGECKO_API_KEY"] = KLUCZ
        os.environ["COINGECKO_DEMO"] = "1"
        wyczysc_pamiec()

    def tearDown(self):
        wyczysc_pamiec()
        for nazwa, wartosc in self._env.items():
            if wartosc is None:
                os.environ.pop(nazwa, None)
            else:
                os.environ[nazwa] = wartosc

    def test_adres_puli_nie_jest_mintem(self):
        self.assertNotEqual(PULA_SOL_USDC, SOL_MINT)
        self.assertNotEqual(PULA_SOL_USDC, USDC_MINT)
        url = url_puli()
        self.assertIn(f"/onchain/networks/solana/pools/{PULA_SOL_USDC}", url)
        self.assertNotIn(f"/pools/{SOL_MINT}", url)
        self.assertNotIn(f"/pools/{USDC_MINT}", url)
        self.assertNotIn("token_price", url)
        self.assertNotIn(KLUCZ, url)

    def test_poprawne_dane(self):
        widziane = {}

        def otwieracz(url, timeout, naglowki):
            widziane["url"] = url
            widziane["naglowki"] = dict(naglowki)
            self.assertNotIn(KLUCZ, url)
            self.assertEqual(naglowki["x-cg-demo-api-key"], KLUCZ)
            return 200, json.dumps(_payload()).encode("utf-8")

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(wynik["adres_puli"], PULA_SOL_USDC)
        self.assertEqual(wynik["rodzaj"], "pool")
        self.assertEqual(wynik["dex"], "Orca")
        self.assertEqual(wynik["token_sol"], SOL_MINT)
        self.assertEqual(wynik["token_usdc"], USDC_MINT)
        self.assertAlmostEqual(wynik["cena_sol_usd"], 67.5)
        self.assertAlmostEqual(wynik["plynnosc_usd"], 17103576.74)
        self.assertAlmostEqual(wynik["wolumen_24h_usd"], 2500.5)
        self.assertEqual(wynik["transakcje_24h"], 10)
        self.assertEqual(wynik["transakcje_24h_stan"], "liczba")
        self.assertEqual(wynik["czas_pobrania_utc"], "2026-12-03T17:48:45+00:00")
        self.assertEqual(wynik["atrybucja"], "Data by Coingecko API")
        self.assertEqual(wynik["blad"], "")
        self.assertFalse(wynik["z_cache"])
        self.assertTrue(wynik["dry_run"])
        self.assertEqual(wynik["wyslano_on_chain"], "nie")
        self.assertNotIn(KLUCZ, json.dumps(wynik))
        self.assertIn("api.coingecko.com", widziane["url"])

    def test_cena_sol_gdy_sol_jest_tokenem_kwotowanym(self):
        sparsowane = parsuj_pule(
            _payload(base=USDC_MINT, quote=SOL_MINT, cena="0.999", cena_quote="70.25")
        )
        self.assertAlmostEqual(sparsowane["cena_sol_usd"], 70.25)

    def test_zero_transakcji_zostaje_zerem(self):
        def otwieracz(url, timeout, naglowki):
            return 200, json.dumps(_payload(buys=0, sells=0, wolumen="0", plynnosc="0")).encode()

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(wynik["transakcje_24h"], 0)
        self.assertEqual(wynik["transakcje_24h_stan"], "zero")
        self.assertEqual(wynik["wolumen_24h_usd"], 0.0)
        self.assertEqual(wynik["plynnosc_usd"], 0.0)
        self.assertEqual(wynik["blad"], "")

    def test_brak_transakcji_nie_jest_zerem(self):
        def otwieracz(url, timeout, naglowki):
            return 200, json.dumps(_payload(pomin_tx=True, wolumen=None, plynnosc=None, cena=None)).encode()

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        self.assertIsNone(wynik["transakcje_24h"])
        self.assertEqual(wynik["transakcje_24h_stan"], "brak")
        self.assertNotEqual(wynik["transakcje_24h_stan"], "zero")
        self.assertIsNone(wynik["wolumen_24h_usd"])
        self.assertIsNone(wynik["plynnosc_usd"])
        self.assertIsNone(wynik["cena_sol_usd"])
        self.assertEqual(wynik["blad"], "")
        self.assertEqual(wynik["atrybucja"], "Data by Coingecko API")
        self.assertEqual(wynik["czas_pobrania_utc"], "2026-12-03T17:48:45+00:00")

    def test_brak_jednej_strony_transakcji_nie_jest_zerem(self):
        sparsowane = parsuj_pule(_payload(pomin_sells=True, buys=0))
        self.assertIsNone(sparsowane["transakcje_24h"])
        self.assertEqual(sparsowane["transakcje_24h_stan"], "brak")

    def test_brak_okna_h24_nie_jest_zerem(self):
        sparsowane = parsuj_pule(_payload(pomin_h24=True))
        self.assertIsNone(sparsowane["transakcje_24h"])
        self.assertEqual(sparsowane["transakcje_24h_stan"], "brak")

    def test_blad_api_http(self):
        def otwieracz(url, timeout, naglowki):
            return 502, b'{"error":"upstream"}'

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(wynik["blad"], "błąd API (HTTP 502)")
        self.assertEqual(wynik["http"], 502)
        self.assertIsNone(wynik["cena_sol_usd"])
        self.assertIsNone(wynik["transakcje_24h"])
        self.assertEqual(wynik["transakcje_24h_stan"], "brak")
        self.assertEqual(wynik["czas_pobrania_utc"], "2026-12-03T17:48:45+00:00")
        self.assertEqual(wynik["atrybucja"], "Data by Coingecko API")
        self.assertNotIn("upstream", json.dumps(wynik))
        self.assertNotIn(KLUCZ, json.dumps(wynik))

    def test_blad_api_nie_ujawnia_klucza(self):
        def otwieracz(url, timeout, naglowki):
            raise TimeoutError(f"timeout {KLUCZ}")

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(wynik["blad"], "błąd API")
        self.assertNotIn(KLUCZ, json.dumps(wynik))

        def z_trescia(url, timeout, naglowki):
            raise RuntimeError(f"host odrzucił {KLUCZ}")

        wyczysc_pamiec()
        wynik = odczyt(teraz=30, czas=CZAS, otwieracz=z_trescia)
        self.assertNotIn(KLUCZ, json.dumps(wynik))
        self.assertIn("[redacted]", wynik["blad"])

    def test_niepoprawny_json_to_blad_api(self):
        def otwieracz(url, timeout, naglowki):
            return 200, b"nie-json"

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(wynik["blad"], "błąd API")
        self.assertIsNone(wynik["cena_sol_usd"])

    def test_odpowiedz_tokenem_nie_jest_pula(self):
        def otwieracz(url, timeout, naglowki):
            return 200, json.dumps(_payload(typ="token", adres=SOL_MINT)).encode()

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(wynik["blad"], "odpowiedź nie jest pulą SOL/USDC")
        self.assertEqual(wynik["adres_puli"], PULA_SOL_USDC)
        self.assertIsNone(wynik["cena_sol_usd"])

    def test_bez_klucza_nie_wola_sieci(self):
        os.environ["COINGECKO_API_KEY"] = "  "

        def otwieracz(url, timeout, naglowki):
            raise AssertionError(url)

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(wynik["blad"], "niedostępne")
        self.assertIsNone(wynik["cena_sol_usd"])
        self.assertEqual(wynik["transakcje_24h_stan"], "brak")

    def test_pamiec_podreczna_nie_wola_api_ponownie(self):
        licznik = {"n": 0}

        def otwieracz(url, timeout, naglowki):
            licznik["n"] += 1
            return 200, json.dumps(_payload(cena="10")).encode()

        pierwszy = odczyt(teraz=100, czas=CZAS, otwieracz=otwieracz)
        drugi = odczyt(
            teraz=100 + zaufanie_ceny.PAMIEC_S - 0.1,
            czas=datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc),
            otwieracz=otwieracz,
        )
        self.assertEqual(licznik["n"], 1)
        self.assertFalse(pierwszy["z_cache"])
        self.assertTrue(drugi["z_cache"])
        self.assertEqual(drugi["czas_pobrania_utc"], pierwszy["czas_pobrania_utc"])
        self.assertAlmostEqual(drugi["cena_sol_usd"], 10.0)

        trzeci = odczyt(teraz=100 + zaufanie_ceny.PAMIEC_S, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(licznik["n"], 2)
        self.assertFalse(trzeci["z_cache"])

    def test_blad_api_nie_zostaje_w_pamieci(self):
        licznik = {"n": 0}

        def otwieracz(url, timeout, naglowki):
            licznik["n"] += 1
            return 429, b""

        odczyt(teraz=1, czas=CZAS, otwieracz=otwieracz)
        odczyt(teraz=2, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(licznik["n"], 2)

    def test_zakladka_nie_zmienia_odswiezania_panelu(self):
        app = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn("setInterval(refresh,30000)", app)
        self.assertIn("setInterval(refreshDesk,400)", app)
        self.assertEqual(app.count('"/api/zaufanie-ceny"'), 2)
        refresh = app[app.index("async function refresh()") : app.index("function plNum")]
        desk = app[app.index("async function refreshDesk()") : app.index("function pokazZakladke")]
        self.assertNotIn("zaufanie", refresh)
        self.assertNotIn("zaufanie", desk)
        self.assertIn('fetch("/api/zaufanie-ceny"', app[app.index("async function pobierzZaufanie") : app.index("\nrefresh();")])
        self.assertIn("Czy tej cenie można ufać?", app)
        self.assertIn("Data by Coingecko API", app)
        self.assertNotIn(KLUCZ, app)
        self.assertNotIn("send_transaction", app)
        self.assertNotIn("Keypair", app)
        modul = Path(zaufanie_ceny.__file__).read_text(encoding="utf-8")
        self.assertNotIn("send_transaction", modul)
        self.assertNotIn("Keypair", modul)
        self.assertNotIn("COINGECKO_API_KEY=", modul)


if __name__ == "__main__":
    unittest.main()
