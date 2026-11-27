import csv
import os
import tempfile
import time
import unittest
from pathlib import Path

import stanowisko
from stanowisko import (
    AKCJE_HANDLOWE,
    MAX_POSLIZG,
    MAX_UDZIAL,
    SOL_MINT,
    STOP_LOSS,
    ZAKAZANE_AKCJE,
    scal_kwotowanie,
    decyzja_luki,
    decyzja_monety,
    dobierz_udzial,
    luka_pul,
    monety_ze_skanera,
    ocen_radar,
    ocen_shield,
    parsuj_binance,
    parsuj_jupiter,
    parsuj_kraken,
    parsuj_mint_rpc,
    parsuj_okx,
    tripwire,
    wymiary_z_rynku,
    zablokuj_wyplate,
    zbuduj_monete,
    zlecenie_probne,
)


def _swieze(cena, host):
    return {
        "cena": cena,
        "pobrano": time.monotonic(),
        "blad": "",
        "host": host,
        "nieudane": False,
    }


def _radar(jup, cex):
    ceny = {"Jupiter": _swieze(jup, "lite-api.jup.ag")}
    for nazwa, cena in zip(("Binance", "OKX", "Kraken"), cex):
        ceny[nazwa] = _swieze(cena, nazwa.lower())
    return ocen_radar(ceny)


def _shield_bazowy():
    return ocen_shield({
        "bazowy": True,
        "sprawdzono_emisje": True,
        "mint_authority": None,
        "freeze_authority": None,
        "holders": [],
        "lp_locked_pct": None,
    })


def _shield_czysty():
    return ocen_shield({
        "bazowy": False,
        "sprawdzono_emisje": True,
        "mint_authority": None,
        "freeze_authority": None,
        "fee_bps": 0,
        "holders": [{"udzial": 0.04, "konto": "A", "wlasciciel": "Wallet111"}],
        "lp_locked_pct": 90,
        "buys": 80,
        "sells": 20,
    })


class TestStanowisko(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["PANEL_DZIENNIK"] = str(Path(cls._tmp.name) / "uzasadnienia.csv")
        stanowisko._dziennik_gotowy = False
        stanowisko._dziennik.clear()

    @classmethod
    def tearDownClass(cls):
        stanowisko.stop()
        cls._tmp.cleanup()

    def setUp(self):
        stanowisko._cooldown.clear()

    def test_limity_sa_twarde(self):
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(MAX_UDZIAL, 0.35)
        self.assertEqual(MAX_POSLIZG, 0.015)
        self.assertEqual(STOP_LOSS, -0.05)
        self.assertIn("WYPLATA", ZAKAZANE_AKCJE)
        self.assertEqual(AKCJE_HANDLOWE, {"KUP", "SPRZEDAJ"})

    def test_udzial_nie_przekracza_35_procent(self):
        self.assertLessEqual(dobierz_udzial(0), 0.35)
        self.assertLessEqual(dobierz_udzial(1), 0.35)
        self.assertLessEqual(dobierz_udzial(9), 0.35)
        self.assertAlmostEqual(dobierz_udzial(1), 0.35)

    def test_tripwire_odrzuca_za_duzy_udzial_poslizg_i_stop(self):
        ok = {"akcja": "KUP", "udzial": 0.35, "poslizg": 0.015, "stop": -0.05}
        self.assertTrue(tripwire(ok)["ok"])
        self.assertTrue(tripwire({**ok, "stop": -0.03})["ok"])
        self.assertFalse(tripwire({**ok, "udzial": 0.3500001})["ok"])
        self.assertFalse(tripwire({**ok, "poslizg": 0.016})["ok"])
        self.assertFalse(tripwire({**ok, "stop": -0.06})["ok"])
        self.assertFalse(tripwire({**ok, "akcja": "WYPLATA"})["ok"])
        self.assertFalse(tripwire({**ok, "akcja": "TRANSFER"})["ok"])

    def test_zlecenie_probne_zostaje_w_dzienniku(self):
        sciezka = Path(self._tmp.name) / "probne.csv"
        wiersz = zlecenie_probne(
            akcja="KUP",
            udzial=0.05,
            sciezka=sciezka,
            shield=_shield_bazowy(),
            radar=_radar(100.0, (100.2, 100.2, 100.2)),
            kapital=1000.0,
            czytaj_stan=False,
        )
        self.assertEqual(wiersz["status"], "ZATWIERDZONA_NIEWYSLANA")
        self.assertEqual(wiersz["akcja"], "KUP")
        self.assertEqual(wiersz["wyslano_on_chain"], "nie")
        self.assertLessEqual(float(wiersz["udzial_kapitalu"]), 0.35)
        self.assertAlmostEqual(float(wiersz["poslizg_max"]), 0.015)
        self.assertAlmostEqual(float(wiersz["stop_loss"]), -0.05)
        self.assertIn("DRY_RUN", wiersz["uzasadnienie"])
        self.assertIn("Wypłata środków jest zablokowana", wiersz["uzasadnienie"])
        za_duze = zlecenie_probne(
            akcja="KUP",
            udzial=0.5,
            sciezka=sciezka,
            shield=_shield_bazowy(),
            radar=_radar(100.0, (100.2, 100.2, 100.2)),
            kapital=1000.0,
            czytaj_stan=False,
        )
        self.assertEqual(za_duze["status"], "ODRZUCONA")
        self.assertEqual(za_duze["udzial_kapitalu"], "0.0000")
        zakaz = zlecenie_probne(akcja="WYPLATA", sciezka=sciezka, czytaj_stan=False)
        self.assertEqual(zakaz["status"], "ZAKAZANA")
        self.assertEqual(zakaz["wyslano_on_chain"], "nie")
        with sciezka.open(encoding="utf-8", newline="") as handle:
            zapis = list(csv.DictReader(handle))
        self.assertEqual(len(zapis), 3)
        self.assertTrue(all(wiersz["wyslano_on_chain"] == "nie" for wiersz in zapis))

    def test_wyplata_zawsze_zakazana_i_z_uzasadnieniem(self):
        sciezka = Path(self._tmp.name) / "wyplata.csv"
        wiersz = zablokuj_wyplate("/api/wyplata", sciezka)
        self.assertEqual(wiersz["status"], "ZAKAZANA")
        self.assertEqual(wiersz["akcja"], "WYPLATA")
        self.assertEqual(wiersz["udzial_kapitalu"], "0")
        self.assertEqual(wiersz["wyslano_on_chain"], "nie")
        self.assertIn("Wypłata środków jest zablokowana", wiersz["uzasadnienie"])
        with sciezka.open(encoding="utf-8", newline="") as handle:
            zapis = list(csv.DictReader(handle))
        self.assertEqual(len(zapis), 1)
        self.assertIn("uzasadnienie", zapis[0])
        self.assertTrue(zapis[0]["uzasadnienie"])

    def test_kod_nie_wysyla_transakcji(self):
        tekst = Path(stanowisko.__file__).read_text(encoding="utf-8")
        self.assertIn('WYSLANO_ON_CHAIN = "nie"', tekst)
        self.assertNotIn("send_transaction", tekst)
        self.assertNotIn("Keypair", tekst)
        self.assertNotIn('wyslano_on_chain = "tak"', tekst)

    def test_parsery_cen(self):
        self.assertAlmostEqual(
            parsuj_jupiter({SOL_MINT: {"usdPrice": 71.9}}),
            71.9,
        )
        self.assertAlmostEqual(parsuj_binance({"price": "71.99"}), 71.99)
        self.assertAlmostEqual(parsuj_okx({"data": [{"last": "71.98"}]}), 71.98)
        self.assertAlmostEqual(
            parsuj_kraken({"result": {"SOLUSD": {"c": ["71.93", "0.2"]}}}),
            71.93,
        )

    def test_chwilowy_blad_zostawia_swieza_cene(self):
        teraz = 1000.0
        poprzednia = {
            "zrodlo": "Jupiter",
            "cena": 71.8,
            "blad": "",
            "nieudane": False,
            "pobrano": teraz - 0.4,
            "host": "lite-api.jup.ag",
        }
        utrzymana = scal_kwotowanie(
            poprzednia,
            {"cena": None, "blad": "HTTP 429", "pobrano": teraz},
            teraz,
        )
        self.assertEqual(utrzymana["cena"], 71.8)
        self.assertEqual(utrzymana["blad"], "")
        self.assertFalse(utrzymana["nieudane"])
        przedawniona = scal_kwotowanie(
            {**poprzednia, "pobrano": teraz - 3},
            {"cena": None, "blad": "HTTP 429", "pobrano": teraz},
            teraz,
        )
        self.assertTrue(przedawniona["nieudane"])
        self.assertEqual(przedawniona["blad"], "HTTP 429")

    def test_radar_liczy_luke_wobec_mediany(self):
        radar = _radar(100.0, (101.0, 102.0, 103.0))
        self.assertTrue(radar["swieze"])
        self.assertAlmostEqual(radar["mediana_cex"], 102.0)
        self.assertAlmostEqual(radar["luka"], (100 - 102) / 102)
        self.assertGreater(radar["wynik_luki"], 0)
        self.assertLessEqual(radar["wynik_luki"], 100)

    def test_wymiary_w_skali_0_100(self):
        wymiary = wymiary_z_rynku(
            {
                "plynnosc_usd": 100_000,
                "zmiana_h1_pct": 2.5,
                "buys": 70,
                "sells": 30,
                "volume_h1": 25_000,
                "txns_h1": 200,
            },
            0.005,
        )
        for nazwa in ("luki", "plynnosc", "dynamika", "przeplywy", "hype"):
            self.assertGreaterEqual(wymiary[nazwa], 0)
            self.assertLessEqual(wymiary[nazwa], 100)
        self.assertAlmostEqual(wymiary["luki"], 50.0)
        self.assertAlmostEqual(wymiary["dynamika"], 50.0)
        self.assertGreater(wymiary["przeplywy"], 50)

    def test_shield_honeypot_emisja_i_koncentracja(self):
        honeypot = ocen_shield({
            "bazowy": False,
            "sprawdzono_emisje": True,
            "mint_authority": None,
            "freeze_authority": "FreezeAuthority111",
            "holders": [{"udzial": 0.05}],
            "lp_locked_pct": 100,
            "buys": 10,
            "sells": 10,
        })
        self.assertTrue(honeypot["honeypot"])
        self.assertEqual(honeypot["werdykt"], "BLOKADA")

        emisja = ocen_shield({
            "bazowy": False,
            "sprawdzono_emisje": True,
            "mint_authority": "MintAuthority111",
            "freeze_authority": None,
            "holders": [{"udzial": 0.05}],
            "lp_locked_pct": 100,
        })
        self.assertEqual(emisja["emisja"], "otwarta")
        self.assertEqual(emisja["werdykt"], "BLOKADA")
        self.assertFalse(emisja["honeypot"])

        wieloryb = ocen_shield({
            "bazowy": False,
            "sprawdzono_emisje": True,
            "mint_authority": None,
            "freeze_authority": None,
            "holders": [{"udzial": 0.45, "wlasciciel": "Whale111"}],
            "lp_locked_pct": 80,
        })
        self.assertEqual(wieloryb["werdykt"], "BLOKADA")
        self.assertIn("45.0%", wieloryb["powody"][0])

        czysty = _shield_czysty()
        self.assertEqual(czysty["werdykt"], "CZYSTO")
        self.assertEqual(czysty["lp_zablokowana_pct"], 90.0)

    def test_decyzja_sol_trzyma_limity_i_zapisuje_uzasadnienie(self):
        radar = _radar(100.0, (102.0, 102.0, 102.0))
        wiersz = decyzja_luki(radar, _shield_bazowy(), 1000.0)
        self.assertIsNotNone(wiersz)
        self.assertEqual(wiersz["akcja"], "KUP")
        self.assertEqual(wiersz["status"], "ZATWIERDZONA_NIEWYSLANA")
        self.assertLessEqual(float(wiersz["udzial_kapitalu"]), 0.35)
        self.assertAlmostEqual(float(wiersz["poslizg_max"]), 0.015)
        self.assertAlmostEqual(float(wiersz["stop_loss"]), -0.05)
        self.assertEqual(wiersz["wyslano_on_chain"], "nie")
        self.assertIn("Wypłata środków jest zablokowana", wiersz["uzasadnienie"])
        self.assertIn("Radar", wiersz["uzasadnienie"])
        self.assertIn("Tripwire", wiersz["uzasadnienie"])
        self.assertIsNone(decyzja_luki(radar, _shield_bazowy(), 1000.0))

    def test_shield_blokuje_luke_sol(self):
        radar = _radar(100.0, (102.0, 102.0, 102.0))
        shield = ocen_shield({
            "bazowy": False,
            "sprawdzono_emisje": True,
            "mint_authority": None,
            "freeze_authority": "FreezeAuthority111",
            "lp_locked_pct": 100,
            "holders": [{"udzial": 0.01}],
        })
        wiersz = decyzja_luki(radar, shield, 1000.0)
        self.assertEqual(wiersz["status"], "ODRZUCONA")
        self.assertEqual(wiersz["udzial_kapitalu"], "0.0000")
        self.assertIn("honeypot", wiersz["uzasadnienie"])

    def test_moneta_bez_mint_jest_odrzucona(self):
        moneta = zbuduj_monete(
            "MEME",
            "",
            {
                "plynnosc_usd": 80_000,
                "zmiana_h1_pct": 6,
                "buys": 90,
                "sells": 10,
                "volume_h1": 40_000,
                "txns_h1": 300,
            },
            _shield_czysty(),
            None,
            False,
            "kupna 90, sprzedaż 10",
        )
        wiersz = decyzja_monety(moneta, 1000.0)
        self.assertEqual(wiersz["status"], "ODRZUCONA")
        self.assertIn("mint", wiersz["uzasadnienie"])

    def test_czysta_moneta_mieci_sie_w_35_procent(self):
        moneta = zbuduj_monete(
            "BONK",
            "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
            {
                "plynnosc_usd": 500_000,
                "zmiana_h1_pct": 4,
                "buys": 80,
                "sells": 20,
                "volume_h1": 200_000,
                "txns_h1": 100,
                "para": "BONK/SOL",
                "dex": "raydium",
            },
            _shield_czysty(),
            None,
            False,
            "kupna 80, sprzedaż 20",
        )
        wiersz = decyzja_monety(moneta, 2000.0)
        self.assertEqual(wiersz["status"], "ZATWIERDZONA_NIEWYSLANA")
        self.assertEqual(wiersz["akcja"], "KUP")
        self.assertLessEqual(float(wiersz["udzial_kapitalu"]), MAX_UDZIAL)
        self.assertLessEqual(float(wiersz["kwota_usd"]), 2000.0 * MAX_UDZIAL)
        self.assertIn("Orca", wiersz["uzasadnienie"])
        self.assertIn("Pulse", wiersz["uzasadnienie"])
        self.assertIn("Shield", wiersz["uzasadnienie"])

    def test_skaner_bez_pliku(self):
        self.assertEqual(monety_ze_skanera(Path(self._tmp.name) / "brak"), [])

    def test_skaner_czyta_mint_i_pomija_sol(self):
        base = Path(self._tmp.name) / "skaner"
        base.mkdir(exist_ok=True)
        with (base / "wyniki.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=["token", "cena_usd", "plynnosc_usd", "wolumen_24h_usd"],
            )
            writer.writeheader()
            writer.writerow({
                "token": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
                "cena_usd": "0.00002",
                "plynnosc_usd": "120000",
                "wolumen_24h_usd": "40000",
            })
            writer.writerow({
                "token": SOL_MINT,
                "cena_usd": "70",
                "plynnosc_usd": "1000",
                "wolumen_24h_usd": "1000",
            })
            writer.writerow({
                "token": "TICKER",
                "cena_usd": "1",
                "plynnosc_usd": "5000",
                "wolumen_24h_usd": "100",
            })
        monety = monety_ze_skanera(base)
        self.assertEqual(len(monety), 2)
        self.assertEqual(monety[0]["mint"], "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263")
        self.assertEqual(monety[1]["mint"], "")
        self.assertEqual(monety[1]["nazwa"], "TICKER")

    def test_luka_pul_ignoruje_plytkie_pary(self):
        self.assertIsNone(luka_pul([{"price_usd": 1, "plynnosc_usd": 100}]))
        self.assertAlmostEqual(
            luka_pul([
                {"price_usd": 10, "plynnosc_usd": 20_000},
                {"price_usd": 11, "plynnosc_usd": 20_000},
                {"price_usd": 40, "plynnosc_usd": 100},
            ]),
            0.1,
        )

    def test_mint_rpc_oplata(self):
        info = parsuj_mint_rpc({
            "result": {
                "value": {
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": 9,
                                "freezeAuthority": None,
                                "mintAuthority": None,
                                "supply": "10",
                                "extensions": [{
                                    "extension": "transferFeeConfig",
                                    "state": {
                                        "newerTransferFee": {"transferFeeBasisPoints": 800}
                                    },
                                }],
                            }
                        }
                    }
                }
            }
        })
        self.assertEqual(info["fee_bps"], 800)
        self.assertIsNone(info["mint_authority"])

    def test_petla_porownuje_ceny_i_zapisuje_decyzje_w_limitach(self):
        def otwieracz(url, data=None, timeout=1):
            if "jup.ag" in url:
                return {SOL_MINT: {"usdPrice": 100.0}}
            if "binance" in url:
                return {"price": "102"}
            if "okx.com" in url:
                return {"data": [{"last": "102"}]}
            if "kraken.com" in url:
                return {"result": {"SOLUSD": {"c": ["102", "1"]}}}
            raise AssertionError(url)

        stanowisko._state["monety"] = [{
            "bazowy": True,
            "nazwa": "SOL",
            "shield": _shield_bazowy(),
            "rynek": {"plynnosc_usd": 1_000_000, "zmiana_h1_pct": 1.0, "buys": 10, "sells": 10},
            "wymiary": {
                "luki": 0,
                "plynnosc": 80,
                "dynamika": 20,
                "przeplywy": 50,
                "hype": 10,
            },
            "przeplyw_opis": "test",
        }]
        stanowisko._cache.clear()
        sciezka = Path(os.environ["PANEL_DZIENNIK"])
        stanowisko.start(otwieracz=otwieracz, oceny=False)
        wiersze = []
        try:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                cykl = stanowisko._state["cykl"]
                if sciezka.is_file():
                    with sciezka.open(encoding="utf-8", newline="") as handle:
                        wiersze = list(csv.DictReader(handle))
                if cykl >= 3 and wiersze:
                    break
                time.sleep(0.05)
        finally:
            stanowisko.stop()
        self.assertGreaterEqual(stanowisko._state["cykl"], 3)
        self.assertEqual(len(wiersze), 1)
        wiersz = wiersze[0]
        self.assertEqual(wiersz["moneta"], "SOL")
        self.assertEqual(wiersz["akcja"], "KUP")
        self.assertEqual(wiersz["status"], "ZATWIERDZONA_NIEWYSLANA")
        self.assertLessEqual(float(wiersz["udzial_kapitalu"]), 0.35)
        self.assertEqual(wiersz["wyslano_on_chain"], "nie")
        self.assertIn("Wypłata środków jest zablokowana", wiersz["uzasadnienie"])
        self.assertNotIn("WYPLATA", [wiersz["akcja"]])


if __name__ == "__main__":
    unittest.main()
