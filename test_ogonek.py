#!/usr/bin/env python3
"""Offline tests for the Long Tail tab. No network and no real .env key."""

import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path

import ogonek
from ogonek import (
    SOL_MINT,
    USDC_MINT,
    odczyt,
    parsuj_ceny,
    parsuj_info,
    parsuj_trending,
    porownaj_shield,
    url_ceny,
    url_info,
    url_trending,
    werdykt,
    wniosek,
    wyczysc_pamiec,
)

CZAS = datetime(2026, 12, 3, 23, 20, 0, tzinfo=timezone.utc)
KLUCZ = "klucz-testowy-ogonek"
BB84 = "BB843oCDKgqZyQXiGfF5RAHF1ZYsEBQx8oxGq5dPZqHq"
PULA_BB84 = "JDr2NLW1FArFFxUGpz39xiz7mfWiVqZd8zgxWD4gHEry"


def _info(
    mint=SOL_MINT,
    name="Wrapped SOL",
    symbol="SOL",
    gt=89.61,
    mint_auth="no",
    freeze="no",
    holders=4350565,
    top10="60.5248",
    honeypot="unknown",
    verified=True,
    pomin_holders=False,
):
    attributes = {
        "address": mint,
        "name": name,
        "symbol": symbol,
        "gt_score": gt,
        "gt_verified": verified,
        "mint_authority": mint_auth,
        "freeze_authority": freeze,
        "is_honeypot": honeypot,
    }
    if not pomin_holders:
        attributes["holders"] = {
            "count": holders,
            "distribution_percentage": {"top_10": top10, "rest": "39.4752"},
        }
    return {"data": {"id": "solana_" + mint, "type": "token", "attributes": attributes}}


def _ceny(mapa):
    prices = {}
    zmiany = {}
    plynnosc = {}
    for mint, wartosci in mapa.items():
        prices[mint] = wartosci["cena"]
        if "zmiana" in wartosci:
            zmiany[mint] = wartosci["zmiana"]
        if "plynnosc" in wartosci:
            plynnosc[mint] = wartosci["plynnosc"]
    attributes = {"token_prices": prices}
    if zmiany:
        attributes["h24_price_change_percentage"] = zmiany
    if plynnosc:
        attributes["total_reserve_in_usd"] = plynnosc
    return {
        "data": {
            "id": "test-price",
            "type": "simple_token_price",
            "attributes": attributes,
        }
    }


def _trending(mint=BB84, w_skanerze_mint=None, base_mint=None, quote_mint=None, name=None):
    base = base_mint or mint
    quote = quote_mint or SOL_MINT
    return {
        "data": [
            {
                "id": "solana_" + PULA_BB84,
                "type": "pool",
                "attributes": {
                    "address": PULA_BB84,
                    "name": name or "BB84 / SOL",
                    "base_token_price_usd": "0.00016",
                    "quote_token_price_usd": "67.99",
                    "reserve_in_usd": "34158.5",
                    "volume_usd": {"h24": "104329.6"},
                },
                "relationships": {
                    "base_token": {"data": {"id": "solana_" + base, "type": "token"}},
                    "quote_token": {"data": {"id": "solana_" + quote, "type": "token"}},
                    "dex": {"data": {"id": "raydium", "type": "dex"}},
                },
            }
        ],
        "included": [
            {
                "id": "solana_" + base,
                "type": "token",
                "attributes": {
                    "address": base,
                    "name": "Wrapped SOL" if base == SOL_MINT else "BB84",
                    "symbol": "SOL" if base == SOL_MINT else "BB84",
                },
            },
            {
                "id": "solana_" + quote,
                "type": "token",
                "attributes": {
                    "address": quote,
                    "name": "Wrapped SOL" if quote == SOL_MINT else "BB84",
                    "symbol": "SOL" if quote == SOL_MINT else "BB84",
                },
            },
            {"id": "raydium", "type": "dex", "attributes": {"name": "Raydium"}},
        ],
    }


class OgonekTest(unittest.TestCase):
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

    def _otwieracz(self, *, sol_info=None, bb84_info=None, ceny=None, trending=None):
        widziane = []

        def otwieracz(url, timeout, naglowki):
            widziane.append((url, dict(naglowki)))
            self.assertNotIn(KLUCZ, url)
            self.assertEqual(naglowki["x-cg-demo-api-key"], KLUCZ)
            if "/token_price/" in url:
                payload = ceny or _ceny({
                    SOL_MINT: {"cena": "67.99", "zmiana": "-3.52", "plynnosc": "16000"},
                    BB84: {"cena": "0.00016", "zmiana": "146.9", "plynnosc": "34158"},
                })
            elif url.endswith("/info") and BB84 in url:
                payload = bb84_info or _info(
                    mint=BB84,
                    name="BB84",
                    symbol="BB84",
                    gt=34.93,
                    mint_auth=None,
                    freeze=None,
                    holders=812,
                    top10="73.9224",
                )
            elif url.endswith("/info"):
                payload = sol_info or _info()
            elif "trending_pools" in url:
                payload = trending or _trending()
            else:
                self.fail("nieoczekiwany url: " + url)
            return 200, json.dumps(payload).encode("utf-8")

        return otwieracz, widziane

    def test_url_nie_ma_klucza_ani_mintu_w_trending(self):
        self.assertIn("/onchain/simple/networks/solana/token_price/" + SOL_MINT, url_ceny([SOL_MINT]))
        self.assertIn("/onchain/networks/solana/tokens/" + SOL_MINT + "/info", url_info(SOL_MINT))
        self.assertIn("/onchain/networks/solana/trending_pools", url_trending())
        self.assertNotIn(KLUCZ, url_ceny([SOL_MINT, BB84]))
        self.assertNotIn(KLUCZ, url_info(BB84))
        self.assertNotIn("honeypot", url_trending())

    def test_parser_info_sol_i_ogona(self):
        sol = parsuj_info(_info(), SOL_MINT)
        self.assertEqual(sol["symbol"], "SOL")
        self.assertAlmostEqual(sol["gt_score"], 89.61)
        self.assertIs(sol["mint_aktywny"], False)
        self.assertIs(sol["freeze_aktywny"], False)
        self.assertIsNone(sol["honeypot"])
        self.assertEqual(sol["posiadacze"], 4350565)
        ogon = parsuj_info(
            _info(
                mint=BB84,
                name="BB84",
                symbol="BB84",
                gt=34.93,
                mint_auth=None,
                freeze=None,
                holders=812,
                top10="73.9224",
            ),
            BB84,
        )
        self.assertIsNone(ogon["mint_aktywny"])
        self.assertAlmostEqual(ogon["top10_pct"], 73.9224)

    def test_werdykt_jest_werdyktem_panelu(self):
        bazowy = werdykt(
            {"mint_aktywny": False, "freeze_aktywny": False, "gt_score": 89.6},
            bazowy=True,
        )
        self.assertEqual(bazowy["werdykt"], "BAZOWY")
        self.assertEqual(bazowy["zrodlo_werdyktu"], "panel")
        uwaga = werdykt(
            {
                "mint_aktywny": None,
                "freeze_aktywny": None,
                "gt_score": 34.9,
                "top10_pct": 73.9,
                "honeypot": None,
            },
            bazowy=False,
        )
        self.assertEqual(uwaga["werdykt"], "UWAGA")
        blokada = werdykt(
            {"mint_aktywny": True, "freeze_aktywny": False, "honeypot": None},
            bazowy=False,
        )
        self.assertEqual(blokada["werdykt"], "BLOKADA")
        czysto = werdykt(
            {
                "mint_aktywny": False,
                "freeze_aktywny": False,
                "gt_score": 80,
                "posiadacze": 1200,
                "top10_pct": 12,
                "honeypot": False,
            },
            bazowy=False,
        )
        self.assertEqual(czysto["werdykt"], "CZYSTO")

    def test_werdykt_gt80_bez_kontroli_nie_jest_czysto(self):
        ocena = werdykt(
            {
                "gt_score": 80,
                "mint_aktywny": None,
                "freeze_aktywny": None,
                "posiadacze": None,
                "top10_pct": None,
                "honeypot": None,
            },
            bazowy=False,
        )
        self.assertEqual(ocena["werdykt"], "NIEZNANY")
        self.assertIn("brak mint", ocena["powody"])
        self.assertIn("brak freeze", ocena["powody"])
        self.assertIn("brak honeypot", ocena["powody"])
        self.assertIn("brak liczby posiadaczy", ocena["powody"])
        self.assertIn("brak udziału top 10", ocena["powody"])
        self.assertNotEqual(ocena["werdykt"], "CZYSTO")

    def test_trending_cena_quote_dla_sol_bb84(self):
        payload = _trending(
            mint=BB84,
            base_mint=SOL_MINT,
            quote_mint=BB84,
            name="SOL / BB84",
        )
        payload["data"][0]["attributes"]["base_token_price_usd"] = "67.99"
        payload["data"][0]["attributes"]["quote_token_price_usd"] = "0.00016"
        sparsowane = parsuj_trending(payload, set())
        self.assertEqual(sparsowane[0]["mint"], BB84)
        self.assertAlmostEqual(sparsowane[0]["cena_usd"], 0.00016)
        self.assertNotAlmostEqual(sparsowane[0]["cena_usd"], 67.99)

    def test_w_skanerze_pelna_lista_mimo_limitu_pobierania(self):
        piaty = "FifthMint11111111111111111111111111111111111"
        monety = [
            {"nazwa": f"T{i}", "mint": f"Mint{i}11111111111111111111111111111111111"}
            for i in range(4)
        ]
        monety.append({"nazwa": "Fifth", "mint": piaty})
        self.assertEqual(len(ogonek._lista_skanera(monety)) - 1, ogonek.LIMIT_SKANERA)
        self.assertIn(piaty, ogonek._minty_skanera(monety))
        payload = _trending(mint=piaty)
        payload["included"][0]["attributes"] = {
            "address": piaty,
            "name": "Fifth",
            "symbol": "FIFTH",
        }
        sparsowane = parsuj_trending(payload, ogonek._minty_skanera(monety))
        self.assertTrue(sparsowane[0]["w_skanerze"])
        self.assertEqual(sparsowane[0]["mint"], piaty)
        wynik = odczyt(
            teraz=50,
            czas=CZAS,
            otwieracz=self._otwieracz(trending=payload)[0],
            monety=monety,
        )
        self.assertTrue(wynik["trending"][0]["w_skanerze"])
        self.assertEqual(len(wynik["tokeny"]) - 1, ogonek.LIMIT_SKANERA)

    def test_odczyt_skanera_i_trending_poza_skanerem(self):
        qi = "8TiMkgvsrat9tM2esko8zVTt99LZLpefUM4SnZaziXaQ"
        otwieracz, widziane = self._otwieracz(trending=_trending(mint=qi))
        wynik = odczyt(
            teraz=10,
            czas=CZAS,
            otwieracz=otwieracz,
            monety=[{"nazwa": "BB84", "mint": BB84, "cena_usd": 0.00017}],
            shield={SOL_MINT: {"emisja": "zablokowana", "freeze": "brak"}},
        )
        sol = next(item for item in wynik["tokeny"] if item["mint"] == SOL_MINT)
        ogon = next(item for item in wynik["tokeny"] if item["mint"] == BB84)
        self.assertEqual(sol["werdykt"], "BAZOWY")
        self.assertEqual(sol["porownanie_shield"], "zgodne")
        self.assertEqual(ogon["werdykt"], "UWAGA")
        self.assertEqual(ogon["zrodlo_werdyktu"], "panel")
        self.assertFalse(wynik["trending"][0]["w_skanerze"])
        self.assertEqual(wynik["trending"][0]["mint"], qi)
        self.assertEqual(wynik["trending"][0]["dex"], "Raydium")
        self.assertEqual(wynik["atrybucja"], "Data by Coingecko API")
        self.assertIn("nie pole CoinGecko", wynik["opis_werdyktu"])
        self.assertTrue(wynik["dry_run"])
        self.assertEqual(wynik["wyslano_on_chain"], "nie")
        self.assertIn("trending pul", wynik["wniosek"])
        self.assertNotIn(KLUCZ, json.dumps(wynik))
        self.assertTrue(any("api.coingecko.com" in url for url, _ in widziane))

    def test_trending_w_skanerze(self):
        sparsowane = parsuj_trending(_trending(), {BB84})
        self.assertTrue(sparsowane[0]["w_skanerze"])
        self.assertEqual(sparsowane[0]["mint"], BB84)
        self.assertAlmostEqual(sparsowane[0]["cena_usd"], 0.00016)

    def test_pula_sol_usdc_nie_jest_ogonem(self):
        payload = _trending(mint=USDC_MINT)
        payload["included"][0]["attributes"] = {
            "address": USDC_MINT,
            "name": "USD Coin",
            "symbol": "USDC",
        }
        self.assertEqual(parsuj_trending(payload, set()), [])

    def test_brak_klucza_nie_wola_sieci(self):
        os.environ.pop("COINGECKO_API_KEY", None)

        def otwieracz(*_args, **_kwargs):
            self.fail("sieć przy braku klucza")

        wynik = odczyt(teraz=1, czas=CZAS, otwieracz=otwieracz, monety=[])
        self.assertTrue(all(item["blad"] == "niedostępne" for item in wynik["tokeny"]))
        self.assertEqual(wynik["tokeny"][0]["mint"], SOL_MINT)
        self.assertEqual(wynik["wniosek"], "Brak liczb do porównania.")

    def test_klucz_nie_wchodzi_do_pliku(self):
        tekst = Path(ogonek.__file__).read_text(encoding="utf-8")
        self.assertNotIn("COINGECKO_API_KEY=", tekst)
        self.assertNotIn(KLUCZ, tekst)
        panel = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn('id="zakladka-ogonek"', panel)
        self.assertIn("/api/ogonek", panel)
        self.assertIn("WERDYKT PANELU, NIE POLE COINGECKO", panel)
        self.assertIn("Data by Coingecko API", panel)
        self.assertIn("data.opis_werdyktu || data.atrybucja", panel)
        self.assertNotIn(KLUCZ, panel)
        self.assertIn("nie pole CoinGecko", Path(ogonek.__file__).read_text(encoding="utf-8"))

    def test_shield_rozbiezne(self):
        info = {"mint_aktywny": False, "freeze_aktywny": False}
        self.assertEqual(
            porownaj_shield(info, {"emisja": "otwarta", "freeze": "brak"}),
            "rozbieżne",
        )
        self.assertEqual(porownaj_shield(info, None), "brak Shield")

    def test_zero_posiadaczy_zostaje_zerem(self):
        sparsowane = parsuj_info(
            _info(holders=0, top10="0", gt=12, mint_auth="no", freeze="no"),
            SOL_MINT,
        )
        self.assertEqual(sparsowane["posiadacze"], 0)
        self.assertEqual(sparsowane["top10_pct"], 0.0)

    def test_brak_holderow_nie_jest_zerem(self):
        sparsowane = parsuj_info(_info(pomin_holders=True), SOL_MINT)
        self.assertIsNone(sparsowane["posiadacze"])
        self.assertIsNone(sparsowane["top10_pct"])

    def test_cache(self):
        otwieracz, widziane = self._otwieracz()
        pierwsze = odczyt(teraz=10, czas=CZAS, otwieracz=otwieracz, monety=[])
        drugie = odczyt(teraz=20, czas=CZAS, otwieracz=otwieracz, monety=[])
        self.assertFalse(pierwsze["z_cache"])
        self.assertTrue(drugie["z_cache"])
        self.assertGreaterEqual(len(widziane), 2)
        self.assertEqual(len(widziane), len([1 for _ in range(len(widziane))]))

    def test_wniosek_pojedynczy(self):
        tekst = wniosek(
            [{"werdykt": "UWAGA", "blad": ""}],
            [{"w_skanerze": False}],
        )
        self.assertIn("1 token skanera", tekst)
        self.assertIn("1 trending", tekst)


if __name__ == "__main__":
    unittest.main()
