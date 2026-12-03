#!/usr/bin/env python3
"""Offline tests for the SOL/USDC pool trust tab. No network and no .env."""

import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path

import zaufanie_ceny
from zaufanie_ceny import (
    PULA_MNIEJ_AKTYWNA,
    PULA_SOL_USDC,
    SOL_MINT,
    USDC_MINT,
    odczyt,
    parsuj_pule,
    url_puli,
    wniosek,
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
    dex_nazwa="Orca",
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
            {"id": "dex", "type": "dex", "attributes": {"name": dex_nazwa}},
        ],
    }


def _pula(wynik, adres):
    return next(item for item in wynik["pule"] if item["adres_puli"] == adres)


def _odpowiedz_dwoch(url, timeout, naglowki, orca=None, druga=None):
    adres = url.split("/pools/")[1].split("?")[0]
    if adres == PULA_MNIEJ_AKTYWNA:
        parametry = {
            "adres": adres,
            "dex_nazwa": "Meteora",
            "cena": "67.4",
            "plynnosc": "200",
            "wolumen": "40",
            "buys": 1,
            "sells": 1,
        }
        parametry.update(druga or {})
    else:
        parametry = {"adres": PULA_SOL_USDC, "dex_nazwa": "Orca"}
        parametry.update(orca or {})
    return 200, json.dumps(_payload(**parametry)).encode("utf-8")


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
        self.assertNotEqual(PULA_MNIEJ_AKTYWNA, SOL_MINT)
        self.assertNotEqual(PULA_MNIEJ_AKTYWNA, USDC_MINT)
        self.assertNotEqual(PULA_SOL_USDC, PULA_MNIEJ_AKTYWNA)
        for adres in (PULA_SOL_USDC, PULA_MNIEJ_AKTYWNA):
            url = url_puli(adres)
            self.assertIn(f"/onchain/networks/solana/pools/{adres}", url)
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
            return _odpowiedz_dwoch(url, timeout, naglowki)

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        orca = _pula(wynik, PULA_SOL_USDC)
        druga = _pula(wynik, PULA_MNIEJ_AKTYWNA)
        self.assertEqual(orca["rodzaj"], "pool")
        self.assertEqual(orca["dex"], "Orca")
        self.assertEqual(orca["token_sol"], SOL_MINT)
        self.assertEqual(orca["token_usdc"], USDC_MINT)
        self.assertAlmostEqual(orca["cena_sol_usd"], 67.5)
        self.assertAlmostEqual(orca["plynnosc_usd"], 17103576.74)
        self.assertAlmostEqual(orca["wolumen_24h_usd"], 2500.5)
        self.assertEqual(orca["transakcje_24h"], 10)
        self.assertEqual(orca["transakcje_24h_stan"], "liczba")
        self.assertEqual(druga["dex"], "Meteora")
        self.assertAlmostEqual(druga["cena_sol_usd"], 67.4)
        self.assertAlmostEqual(druga["plynnosc_usd"], 200)
        self.assertAlmostEqual(druga["wolumen_24h_usd"], 40)
        self.assertEqual(druga["transakcje_24h"], 2)
        self.assertEqual(
            wynik["wniosek"],
            "Podobna cena, ale mniejsza płynność, mniejszy wolumen 24 h i mniej transakcji.",
        )
        self.assertEqual(wynik["czas_pobrania_utc"], "2026-12-03T17:48:45+00:00")
        self.assertEqual(orca["czas_pobrania_utc"], wynik["czas_pobrania_utc"])
        self.assertEqual(druga["czas_pobrania_utc"], wynik["czas_pobrania_utc"])
        self.assertEqual(wynik["atrybucja"], "Data by Coingecko API")
        self.assertEqual(orca["blad"], "")
        self.assertEqual(druga["blad"], "")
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
            return _odpowiedz_dwoch(
                url,
                timeout,
                naglowki,
                orca={"buys": 0, "sells": 0, "wolumen": "0", "plynnosc": "0"},
                druga={"buys": 0, "sells": 0, "wolumen": "0", "plynnosc": "0"},
            )

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        for adres in (PULA_SOL_USDC, PULA_MNIEJ_AKTYWNA):
            pula = _pula(wynik, adres)
            self.assertEqual(pula["transakcje_24h"], 0)
            self.assertEqual(pula["transakcje_24h_stan"], "zero")
            self.assertEqual(pula["wolumen_24h_usd"], 0.0)
            self.assertEqual(pula["plynnosc_usd"], 0.0)
            self.assertEqual(pula["blad"], "")
        self.assertIn("zero", wynik["wniosek"])
        self.assertNotIn("brak danych", wynik["wniosek"])

    def test_brak_transakcji_nie_jest_zerem(self):
        def otwieracz(url, timeout, naglowki):
            return _odpowiedz_dwoch(
                url,
                timeout,
                naglowki,
                orca={"pomin_tx": True, "wolumen": None, "plynnosc": None, "cena": None},
                druga={"pomin_tx": True, "wolumen": None, "plynnosc": None, "cena": None},
            )

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        druga = _pula(wynik, PULA_MNIEJ_AKTYWNA)
        self.assertIsNone(druga["transakcje_24h"])
        self.assertEqual(druga["transakcje_24h_stan"], "brak")
        self.assertNotEqual(druga["transakcje_24h_stan"], "zero")
        self.assertIsNone(druga["wolumen_24h_usd"])
        self.assertIsNone(druga["plynnosc_usd"])
        self.assertIsNone(druga["cena_sol_usd"])
        self.assertEqual(druga["blad"], "")
        self.assertIn("brak danych", wynik["wniosek"])
        self.assertNotIn("zero", wynik["wniosek"])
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
        for adres in (PULA_SOL_USDC, PULA_MNIEJ_AKTYWNA):
            pula = _pula(wynik, adres)
            self.assertEqual(pula["blad"], "błąd API (HTTP 502)")
            self.assertEqual(pula["http"], 502)
            self.assertIsNone(pula["cena_sol_usd"])
            self.assertIsNone(pula["transakcje_24h"])
            self.assertEqual(pula["transakcje_24h_stan"], "brak")
        self.assertEqual(wynik["wniosek"], "Brak liczb do porównania.")
        self.assertEqual(wynik["czas_pobrania_utc"], "2026-12-03T17:48:45+00:00")
        self.assertEqual(wynik["atrybucja"], "Data by Coingecko API")
        self.assertNotIn("upstream", json.dumps(wynik))
        self.assertNotIn(KLUCZ, json.dumps(wynik))

    def test_blad_api_nie_ujawnia_klucza(self):
        def otwieracz(url, timeout, naglowki):
            raise TimeoutError(f"timeout {KLUCZ}")

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(_pula(wynik, PULA_SOL_USDC)["blad"], "błąd API")
        self.assertNotIn(KLUCZ, json.dumps(wynik))

        def z_trescia(url, timeout, naglowki):
            raise RuntimeError(f"host odrzucił {KLUCZ}")

        wyczysc_pamiec()
        wynik = odczyt(teraz=30, czas=CZAS, otwieracz=z_trescia)
        self.assertNotIn(KLUCZ, json.dumps(wynik))
        self.assertIn("[redacted]", _pula(wynik, PULA_MNIEJ_AKTYWNA)["blad"])

    def test_niepoprawny_json_to_blad_api(self):
        def otwieracz(url, timeout, naglowki):
            return 200, b"nie-json"

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        pula = _pula(wynik, PULA_SOL_USDC)
        self.assertEqual(pula["blad"], "błąd API")
        self.assertIsNone(pula["cena_sol_usd"])

    def test_odpowiedz_tokenem_nie_jest_pula(self):
        def otwieracz(url, timeout, naglowki):
            return 200, json.dumps(_payload(typ="token", adres=SOL_MINT)).encode()

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        pula = _pula(wynik, PULA_SOL_USDC)
        self.assertEqual(pula["blad"], "odpowiedź nie jest pulą SOL/USDC")
        self.assertEqual(pula["adres_puli"], PULA_SOL_USDC)
        self.assertIsNone(pula["cena_sol_usd"])

    def test_bez_klucza_nie_wola_sieci(self):
        os.environ["COINGECKO_API_KEY"] = "  "

        def otwieracz(url, timeout, naglowki):
            raise AssertionError(url)

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz)
        for adres in (PULA_SOL_USDC, PULA_MNIEJ_AKTYWNA):
            pula = _pula(wynik, adres)
            self.assertEqual(pula["blad"], "niedostępne")
            self.assertIsNone(pula["cena_sol_usd"])
            self.assertEqual(pula["transakcje_24h_stan"], "brak")

    def test_awaria_jednej_puli_zostawia_druga(self):
        def druga_pada(url, timeout, naglowki):
            if PULA_MNIEJ_AKTYWNA in url:
                raise TimeoutError("druga pula")
            return _odpowiedz_dwoch(url, timeout, naglowki, orca={"cena": "67.5", "plynnosc": "1000", "wolumen": "50", "buys": 8, "sells": 2})

        wynik = odczyt(teraz=10, czas=CZAS, otwieracz=druga_pada)
        orca = _pula(wynik, PULA_SOL_USDC)
        druga = _pula(wynik, PULA_MNIEJ_AKTYWNA)
        self.assertEqual(orca["blad"], "")
        self.assertAlmostEqual(orca["cena_sol_usd"], 67.5)
        self.assertAlmostEqual(orca["plynnosc_usd"], 1000)
        self.assertEqual(orca["transakcje_24h"], 10)
        self.assertEqual(druga["blad"], "błąd API")
        self.assertIsNone(druga["cena_sol_usd"])
        self.assertIn("Pula Orca zostaje na ekranie", wynik["wniosek"])

        wyczysc_pamiec()

        def orca_pada(url, timeout, naglowki):
            if PULA_SOL_USDC in url:
                return 503, b""
            return _odpowiedz_dwoch(
                url,
                timeout,
                naglowki,
                druga={"cena": "66.9", "plynnosc": "300", "wolumen": "20", "buys": 3, "sells": 1},
            )

        wynik = odczyt(teraz=40, czas=CZAS, otwieracz=orca_pada)
        orca = _pula(wynik, PULA_SOL_USDC)
        druga = _pula(wynik, PULA_MNIEJ_AKTYWNA)
        self.assertEqual(orca["blad"], "błąd API (HTTP 503)")
        self.assertIsNone(orca["cena_sol_usd"])
        self.assertEqual(druga["blad"], "")
        self.assertAlmostEqual(druga["cena_sol_usd"], 66.9)
        self.assertAlmostEqual(druga["wolumen_24h_usd"], 20)
        self.assertEqual(druga["transakcje_24h"], 4)
        self.assertIn("Druga pula zostaje na ekranie", wynik["wniosek"])

    def test_wniosek_oddziela_zero_od_braku(self):
        pelna = {
            "blad": "",
            "cena_sol_usd": 67.5,
            "plynnosc_usd": 1000.0,
            "wolumen_24h_usd": 500.0,
            "transakcje_24h": 10,
            "transakcje_24h_stan": "liczba",
        }
        zero = dict(pelna, transakcje_24h=0, transakcje_24h_stan="zero", wolumen_24h_usd=0.0, plynnosc_usd=10.0, cena_sol_usd=67.4)
        brak = dict(pelna, transakcje_24h=None, transakcje_24h_stan="brak", wolumen_24h_usd=None)
        self.assertEqual(
            wniosek(pelna, zero),
            "Podobna cena, mniejsza płynność, mniejszy wolumen 24 h, zero transakcji w drugiej puli.",
        )
        tekst_braku = wniosek(pelna, brak)
        self.assertIn("transakcje 24 h: brak danych", tekst_braku)
        self.assertNotIn("zero", tekst_braku)

    def test_pamiec_podreczna_nie_wola_api_ponownie(self):
        licznik = {"n": 0}

        def otwieracz(url, timeout, naglowki):
            licznik["n"] += 1
            return _odpowiedz_dwoch(url, timeout, naglowki, orca={"cena": "10"})

        pierwszy = odczyt(teraz=100, czas=CZAS, otwieracz=otwieracz)
        drugi = odczyt(
            teraz=100 + zaufanie_ceny.PAMIEC_S - 0.1,
            czas=datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc),
            otwieracz=otwieracz,
        )
        self.assertEqual(licznik["n"], 2)
        self.assertFalse(pierwszy["z_cache"])
        self.assertTrue(drugi["z_cache"])
        self.assertEqual(drugi["czas_pobrania_utc"], pierwszy["czas_pobrania_utc"])
        self.assertAlmostEqual(_pula(drugi, PULA_SOL_USDC)["cena_sol_usd"], 10.0)
        self.assertAlmostEqual(_pula(drugi, PULA_MNIEJ_AKTYWNA)["cena_sol_usd"], 67.4)

        trzeci = odczyt(teraz=100 + zaufanie_ceny.PAMIEC_S, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(licznik["n"], 4)
        self.assertFalse(trzeci["z_cache"])

    def test_blad_api_nie_zostaje_w_pamieci(self):
        licznik = {"n": 0}

        def otwieracz(url, timeout, naglowki):
            licznik["n"] += 1
            return 429, b""

        odczyt(teraz=1, czas=CZAS, otwieracz=otwieracz)
        odczyt(teraz=2, czas=CZAS, otwieracz=otwieracz)
        self.assertEqual(licznik["n"], 4)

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
