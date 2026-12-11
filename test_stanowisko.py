import csv
import http.client
import json
import math
import os
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError

import stanowisko
from stanowisko import (
    AKCJE_HANDLOWE,
    MAX_POSLIZG,
    MAX_UDZIAL,
    SOL_MINT,
    STOP_LOSS,
    SWIEZOSC_S,
    ZAKAZANE_AKCJE,
    opoznienie_ponowienia,
    retry_after_z_naglowka,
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
        os.environ["PANEL_PORTFEL"] = str(Path(cls._tmp.name) / "portfel.json")
        stanowisko._dziennik_gotowy = False
        stanowisko._dziennik.clear()
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""

    @classmethod
    def tearDownClass(cls):
        stanowisko.stop()
        cls._tmp.cleanup()

    def setUp(self):
        stanowisko._cooldown.clear()
        stanowisko._jupiter_reset_do = None
        stanowisko._diagnostyka.clear()
        stanowisko._bledy_od_startu = stanowisko.nowe_bledy_od_startu()
        stanowisko._zamknij_utrzymane()
        stanowisko._ostatnie_zadanie_kraken = None
        stanowisko._ostatnie_zadanie_jupiter = None
        stanowisko._jupiter_slad = {
            "wyslano_utc": None,
            "odstep_s": None,
            "polaczenie": "",
            "status": None,
            "naglowki_limitu": {},
            "powod_czekania": "",
        }
        self._cg_env = {}
        for nazwa in (
            "COINGECKO_API_KEY",
            "COINGECKO_DEMO",
            "COINGECKO_INTERWAL_S",
            "COINGECKO_REFERENCYJNA",
            "KRAKEN_DEADLINE_S",
        ):
            self._cg_env[nazwa] = os.environ.pop(nazwa, None)
        stanowisko._cache.pop("CoinGecko", None)
        stanowisko._cg_stan_logu["klucz"] = None

    def tearDown(self):
        for nazwa, wartosc in getattr(self, "_cg_env", {}).items():
            if wartosc is None:
                os.environ.pop(nazwa, None)
            else:
                os.environ[nazwa] = wartosc
        stanowisko._cache.pop("CoinGecko", None)

    def test_limity_sa_twarde(self):
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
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
        self.assertAlmostEqual(
            parsuj_kraken({"error": [], "result": {"SOLUSD": {"c": ["71.93", "0.2"]}}}),
            71.93,
        )
        with self.assertRaises(ValueError):
            parsuj_kraken({
                "error": ["EService:Unavailable"],
                "result": {"SOLUSD": {"c": ["150", "1"]}},
            })

    def test_blad_nie_odswieza_znacznika_czasu(self):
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
            {"cena": None, "blad": "HTTP 429", "pobrano": teraz, "nieudane": True},
            teraz,
        )
        self.assertEqual(utrzymana["cena"], 71.8)
        self.assertEqual(utrzymana["pobrano"], teraz - 0.4)
        self.assertEqual(utrzymana["blad"], "HTTP 429")
        self.assertTrue(utrzymana["nieudane"])

    def test_jupiter_429_respektuje_retry_after_i_narasta(self):
        naglowek = Message()
        naglowek["Retry-After"] = "5"
        self.assertEqual(retry_after_z_naglowka(naglowek), 5.0)
        self.assertEqual(opoznienie_ponowienia(1, None), 1.0)
        self.assertEqual(opoznienie_ponowienia(2, None), 2.0)
        self.assertEqual(opoznienie_ponowienia(3, None), 4.0)
        self.assertEqual(opoznienie_ponowienia(1, 5), 5.0)
        self.assertEqual(opoznienie_ponowienia(4, 5), 8.0)
        self.assertEqual(opoznienie_ponowienia(10, 1), 60.0)

        def otwieracz(url, timeout=1):
            raise HTTPError(url, 429, "Too Many Requests", naglowek, None)

        wynik = stanowisko._pobierz_zrodlo(
            "Jupiter",
            "https://lite-api.jup.ag/price/v3?ids=sol",
            "parsuj_jupiter",
            otwieracz,
            0.9,
        )
        self.assertIsNone(wynik["cena"])
        self.assertIsNone(wynik["pobrano"])
        self.assertEqual(wynik["blad"], "HTTP 429")
        self.assertEqual(wynik["retry_after"], 5.0)
        self.assertTrue(wynik["nieudane"])
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_POBRANIA_S, 1.0)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)

    def test_jupiter_czeka_na_reset_i_nie_podnosi_swiezosci(self):
        self.assertEqual(
            stanowisko.czekanie_po_odpowiedzi(
                "Jupiter",
                {"blad": "HTTP 429", "retry_after": 5, "reset_za": 1},
                1,
            ),
            5,
        )
        self.assertEqual(
            stanowisko.czekanie_po_odpowiedzi(
                "Jupiter",
                {"blad": "HTTP 429", "retry_after": None, "reset_za": 1.2},
                3,
            ),
            4,
        )
        self.assertEqual(
            stanowisko.czekanie_po_odpowiedzi(
                "Jupiter",
                {"blad": "", "pozostalo": 0, "reset_za": 6},
                0,
            ),
            7,
        )
        self.assertEqual(
            stanowisko.plan_czekania(
                "Jupiter",
                {"blad": "", "pozostalo": 1, "reset_za": 2.744},
                0,
            ),
            (2.0, "harmonogram 2 s"),
        )
        self.assertLessEqual(2.0, stanowisko.SWIEZOSC_S)
        self.assertEqual(
            stanowisko.plan_czekania(
                "Jupiter",
                {"blad": "", "pozostalo": -2, "reset_za": 4},
                0,
            ),
            (5.0, "brak wolnego slotu, x-ratelimit-reset plus zapas"),
        )
        self.assertGreater(5.0, stanowisko.SWIEZOSC_S)
        self.assertEqual(
            stanowisko.czekanie_po_odpowiedzi(
                "Jupiter",
                {"blad": "", "pozostalo": 3, "reset_za": 9},
                0,
            ),
            2,
        )
        self.assertEqual(stanowisko.ZAPAS_OKNA_S, 1.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        naglowek = Message()
        naglowek["x-ratelimit-remaining"] = "0"
        naglowek["x-ratelimit-reset"] = str(time.time() + 3)

        def otwieracz(url, timeout=1):
            raise HTTPError(url, 429, "Too Many Requests", naglowek, None)

        wynik = stanowisko._pobierz_zrodlo(
            "Jupiter",
            "https://lite-api.jup.ag/price/v3?ids=sol",
            "parsuj_jupiter",
            otwieracz,
            0.9,
        )
        self.assertIsNone(wynik["retry_after"])
        self.assertEqual(wynik["pozostalo"], 0.0)
        self.assertGreater(wynik["reset_za"], 1)
        self.assertLess(wynik["reset_za"], 4)
        stanowisko._liczniki["jupiter_zapytania"] = 7
        stanowisko._liczniki["jupiter_429"] = 2
        stanowisko._ostatnie_udane["Jupiter"] = "2026-11-28T01:00:00+00:00"
        stanowisko._nastepne["Jupiter"] = time.monotonic() + 1.6
        budzet = stanowisko.budzet_jupiter()
        self.assertEqual(budzet["endpoint"], "https://lite-api.jup.ag/price/v3")
        self.assertEqual(budzet["zapytania"], 7)
        self.assertEqual(budzet["odpowiedzi_429"], 2)
        self.assertEqual(budzet["ostatnie_udane_utc"], "2026-11-28T01:00:00+00:00")
        self.assertGreater(budzet["ponowienie_za_s"], 0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(
            stanowisko.zrodla_do_pobrania(10.0, {"Jupiter": 15.0}, set()),
            ["Binance", "OKX", "Kraken"],
        )

    def test_urlerror_polaczenia_nie_wchodzi_do_sygnalu(self):
        def otwieracz(url, timeout=1):
            raise URLError(ConnectionResetError(104, "Connection reset by peer"))

        wynik = stanowisko._pobierz_zrodlo(
            "OKX",
            "https://www.okx.com/api/v5/market/ticker?instId=SOL-USDT",
            "parsuj_okx",
            otwieracz,
            0.9,
        )
        self.assertIsNone(wynik["pobrano"])
        self.assertIn("URLError", wynik["blad"])
        self.assertIn("Connection reset", wynik["blad"])
        teraz = 2000.0
        scalona = scal_kwotowanie(
            {
                "zrodlo": "OKX",
                "cena": 70.0,
                "blad": "",
                "nieudane": False,
                "pobrano": teraz - 0.5,
                "host": "www.okx.com",
            },
            wynik,
            teraz,
        )
        self.assertEqual(scalona["pobrano"], teraz - 0.5)
        self.assertEqual(scalona["cena"], 70.0)
        ceny = {
            "Jupiter": {"cena": 100.0, "pobrano": teraz - 0.1, "blad": "", "nieudane": False},
            "Binance": {"cena": 102.0, "pobrano": teraz - 0.1, "blad": "", "nieudane": False},
            "OKX": scalona,
            "Kraken": {"cena": 102.0, "pobrano": teraz - 0.1, "blad": "", "nieudane": False},
        }
        radar = ocen_radar(ceny, teraz=teraz)
        self.assertFalse(radar["swieze"])
        self.assertIsNone(radar["luka"])
        self.assertIsNone(radar["mediana_cex"])
        self.assertIn("Connection reset", radar["powod_wstrzymania"])
        self.assertIn("500 ms", radar["powod_wstrzymania"])
        self.assertIsNone(decyzja_luki(radar, _shield_bazowy(), 1000, teraz=teraz))
        tekst = Path(stanowisko.__file__).read_text(encoding="utf-8")
        self.assertNotIn("CERT_NONE", tekst)
        self.assertNotIn("check_hostname = False", tekst)
        kontekst = stanowisko._kontekst_tls()
        self.assertEqual(kontekst.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(kontekst.check_hostname)

    def test_starzenie_ceny_wstrzymuje_sygnal(self):
        teraz = 5000.0
        wiek = SWIEZOSC_S + 0.6
        ceny = {}
        for nazwa, cena in (
            ("Jupiter", 100.0),
            ("Binance", 101.0),
            ("OKX", 1.0),
            ("Kraken", 103.0),
        ):
            ceny[nazwa] = {
                "cena": cena,
                "pobrano": teraz - wiek,
                "blad": "",
                "nieudane": False,
                "host": nazwa.lower(),
            }
        radar = ocen_radar(ceny, teraz=teraz)
        self.assertFalse(radar["swieze"])
        self.assertIsNone(radar["luka"])
        self.assertIsNone(radar["mediana_cex"])
        self.assertIn("OKX: nieświeża", radar["powod_wstrzymania"])
        self.assertIn(str(round(wiek * 1000)), radar["powod_wstrzymania"])
        self.assertIsNone(decyzja_luki(radar, _shield_bazowy(), 1000, teraz=teraz))
        werdykt = stanowisko._przelicz_werdykt(radar)
        self.assertIn("wstrzymuje sygnał", werdykt)
        self.assertIn("nieświeża", werdykt)

    def test_porownanie_nie_wysyla_http(self):
        przed = stanowisko._liczniki["pobrania"]
        przed_jup = stanowisko._liczniki["jupiter_zapytania"]
        przed_oceny = stanowisko._pomiar["oceny"]
        stanowisko._cykl_cen()
        self.assertGreaterEqual(stanowisko._liczniki["porownania"], 1)
        self.assertEqual(stanowisko._liczniki["pobrania"], przed)
        self.assertEqual(stanowisko._liczniki["jupiter_zapytania"], przed_jup)
        self.assertEqual(stanowisko._pomiar["oceny"], przed_oceny + 1)

    def test_okx_rozwiązuje_najpierw_ipv4(self):
        wywolania = []
        oryginal = socket.getaddrinfo

        def fake(host, port, family=0, socktype=0, proto=0, flags=0):
            wywolania.append(family)
            if family == socket.AF_INET:
                return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.2.3.4", port))]
            if family == socket.AF_INET6:
                return [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::1", port, 0, 0))]
            raise AssertionError(family)

        socket.getaddrinfo = fake
        try:
            adresy = stanowisko._adresy_hosta("www.okx.com", 443)
        finally:
            socket.getaddrinfo = oryginal
        self.assertEqual(wywolania, [socket.AF_INET])
        self.assertEqual(adresy[0][0], socket.AF_INET)
        self.assertNotIn(socket.AF_INET6, wywolania)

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
        stanowisko._nastepne.clear()
        stanowisko._inflight.clear()
        stanowisko._serie_429.clear()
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

    def _ceny_wieku(self, teraz, wiek, blad="", jup=100.0, cex=(100.0, 100.0, 100.0)):
        ceny = {}
        for nazwa, cena in (
            ("Jupiter", jup),
            ("Binance", cex[0]),
            ("OKX", cex[1]),
            ("Kraken", cex[2]),
        ):
            ceny[nazwa] = {
                "cena": None if wiek is None else cena,
                "pobrano": None if wiek is None else teraz - wiek,
                "blad": blad if nazwa == "OKX" else "",
                "nieudane": bool(blad) and nazwa == "OKX",
                "host": nazwa.lower(),
            }
        return ceny

    def test_pomiar_progu_i_powrotu_swiezych_danych(self):
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        pomiar = stanowisko.nowy_pomiar_swiezosci()
        start = "2026-11-28T04:35:00+00:00"

        def krok(teraz, wiek, jup=100.0, cex=(100.0, 100.0, 100.0), blad=""):
            radar = ocen_radar(self._ceny_wieku(teraz, wiek, blad, jup, cex), teraz=teraz)
            stanowisko.dopisz_pomiar_swiezosci(pomiar, radar, teraz, start)
            return radar

        radar = krok(0.0, None)
        self.assertFalse(radar["swieze"])
        krok(0.4, None)
        widok = stanowisko.widok_pomiaru_swiezosci(pomiar, 0.4)
        self.assertEqual(widok["start_utc"], start)
        self.assertEqual(widok["oceny_start"], 2)
        self.assertEqual(widok["przerwy"], 0)
        self.assertEqual(widok["oceny_jakosc"], 0)
        self.assertEqual(widok["oceny_bez_sygnalu"], 0)
        self.assertAlmostEqual(widok["czas_startu_s"], 0.4)

        radar = krok(0.8, 0.1)
        self.assertTrue(radar["swieze"])
        self.assertLess(abs(radar["luka"]), stanowisko.PROG_LUKI)
        krok(1.2, 0.1, jup=100.0, cex=(102.0, 102.0, 102.0))
        radar = krok(1.6, SWIEZOSC_S)
        self.assertTrue(radar["swieze"])
        self.assertEqual(pomiar["przerwy"], 0)

        radar = krok(2.0, SWIEZOSC_S + 0.001)
        self.assertFalse(radar["swieze"])
        self.assertIn("nieświeża", radar["powod_wstrzymania"])
        krok(2.4, SWIEZOSC_S + 0.6)
        widok = stanowisko.widok_pomiaru_swiezosci(pomiar, 2.4)
        self.assertEqual(widok["przerwy"], 1)
        self.assertEqual(widok["oceny_jakosc"], 2)
        self.assertEqual(widok["oceny_bez_sygnalu"], 2)
        self.assertEqual(widok["oceny_sygnal"], 1)
        self.assertAlmostEqual(widok["przerwy_czas_s"], 0.4)
        self.assertIn("nieświeża", widok["najdluzsza_przyczyna"])

        radar = krok(2.8, 0.1)
        self.assertTrue(radar["swieze"])
        widok = stanowisko.widok_pomiaru_swiezosci(pomiar, 2.8)
        self.assertEqual(widok["przerwy"], 1)
        self.assertAlmostEqual(widok["przerwy_czas_s"], 0.8)
        self.assertAlmostEqual(widok["najdluzsza_s"], 0.8)
        self.assertIn("nieświeża", widok["najdluzsza_przyczyna"])
        self.assertEqual(widok["oceny_start"], 2)
        self.assertEqual(widok["oceny"], widok["oceny_start"] + widok["oceny_swieze"] + widok["oceny_jakosc"])
        self.assertEqual(widok["oceny_swieze"], widok["oceny_bez_sygnalu"] + widok["oceny_sygnal"])
        self.assertEqual(widok["procent_swieze"], round(100.0 * widok["oceny_swieze"] / widok["oceny"], 1))

    def test_pomiar_oddziela_start_jakosc_i_brak_sygnalu(self):
        pomiar = stanowisko.nowy_pomiar_swiezosci()
        przed = stanowisko._liczniki["pobrania"]

        def krok(teraz, wiek, blad=""):
            radar = ocen_radar(self._ceny_wieku(teraz, wiek, blad), teraz=teraz)
            stanowisko.dopisz_pomiar_swiezosci(pomiar, radar, teraz, "2026-11-28T04:36:00+00:00")
            return radar

        krok(10.0, None)
        krok(10.4, 0.1)
        krok(10.8, 0.1)
        radar = krok(11.2, 0.2, blad="HTTP 429")
        self.assertIn("HTTP 429", radar["powod_wstrzymania"])
        krok(11.6, 0.1)
        widok = stanowisko.widok_pomiaru_swiezosci(pomiar, 11.6)
        self.assertEqual(widok["oceny_start"], 1)
        self.assertEqual(widok["oceny_bez_sygnalu"], 3)
        self.assertEqual(widok["oceny_sygnal"], 0)
        self.assertEqual(widok["oceny_jakosc"], 1)
        self.assertEqual(widok["przerwy"], 1)
        self.assertAlmostEqual(widok["przerwy_czas_s"], 0.4)
        self.assertIn("HTTP 429", widok["najdluzsza_przyczyna"])
        self.assertEqual(stanowisko._liczniki["pobrania"], przed)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)

    def _radar_stan(self, swieze, luka=0.0, blady=None):
        blady = blady or {}
        zrodla = []
        for nazwa in ("Binance", "OKX", "Kraken"):
            jest = swieze[nazwa]
            zrodla.append({
                "zrodlo": nazwa,
                "swieza": jest,
                "blad": blady.get(nazwa, ""),
                "wiek_ms": None if jest else 4000,
                "cena": 100.0,
            })
        jup = swieze["Jupiter"]
        komplet = all(swieze.values())
        return {
            "swieze": komplet,
            "luka": luka if komplet else None,
            "jupiter_swieza": jup,
            "jupiter_blad": blady.get("Jupiter", ""),
            "jupiter_wiek_ms": None if jup else 4000,
            "zrodla": zrodla,
            "powod_wstrzymania": "test",
        }

    def test_przerwy_nakladajace_sie_nie_dubluja_czasu(self):
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.PROG_LUKI, 0.004)
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertLess(stanowisko.TIMEOUT_BINANCE_S, stanowisko.SWIEZOSC_S)
        pomiar = stanowisko.nowy_pomiar_swiezosci()
        komplet = {"Jupiter": True, "Binance": True, "OKX": True, "Kraken": True}

        def krok(teraz, swieze, blady=None):
            radar = self._radar_stan(swieze, blady=blady)
            stanowisko.dopisz_pomiar_swiezosci(pomiar, radar, teraz, "2026-11-28T07:00:00+00:00")

        krok(0.0, {nazwa: False for nazwa in komplet})
        krok(0.4, komplet)
        oba = dict(komplet)
        oba["Jupiter"] = False
        oba["Binance"] = False
        krok(0.8, oba)
        tylko_binance = dict(komplet)
        tylko_binance["Binance"] = False
        krok(1.6, tylko_binance)
        krok(2.0, komplet)
        widok = stanowisko.widok_pomiaru_swiezosci(pomiar, 2.0)
        self.assertEqual(widok["przerwy"], 1)
        self.assertAlmostEqual(widok["przerwy_czas_s"], 1.2)
        czasy = {item["zrodlo"]: item for item in widok["wedlug_zrodla"]}
        self.assertEqual(czasy["Binance"]["przerwy"], 1)
        self.assertAlmostEqual(czasy["Binance"]["czas_s"], 1.2)
        self.assertEqual(czasy["Jupiter"]["przerwy"], 1)
        self.assertAlmostEqual(czasy["Jupiter"]["czas_s"], 0.8)
        self.assertEqual(czasy["OKX"]["przerwy"], 0)
        self.assertAlmostEqual(czasy["OKX"]["czas_s"], 0.0)
        suma = czasy["Binance"]["czas_s"] + czasy["Jupiter"]["czas_s"]
        self.assertGreater(suma, widok["przerwy_czas_s"])
        self.assertEqual(widok["oceny_bez_sygnalu"], 2)
        self.assertEqual(widok["oceny_start"], 1)
        przyczyny = {item["przyczyna"]: item for item in widok["wedlug_przyczyny"]}
        self.assertAlmostEqual(przyczyny["Binance: nieświeża"]["czas_s"], 1.2)
        self.assertAlmostEqual(przyczyny["Jupiter: nieświeża"]["czas_s"], 0.8)

        krok(3.0, tylko_binance, {"Binance": "HTTP 451"})
        krok(3.4, tylko_binance)
        krok(3.8, komplet)
        widok = stanowisko.widok_pomiaru_swiezosci(pomiar, 3.8)
        self.assertEqual(widok["przerwy"], 2)
        self.assertAlmostEqual(widok["przerwy_czas_s"], 2.0)
        czasy = {item["zrodlo"]: item for item in widok["wedlug_zrodla"]}
        self.assertEqual(czasy["Binance"]["przerwy"], 2)
        self.assertAlmostEqual(czasy["Binance"]["czas_s"], 2.0)
        przyczyny = {item["przyczyna"]: item for item in widok["wedlug_przyczyny"]}
        self.assertEqual(przyczyny["Binance: HTTP 451"]["przerwy"], 1)
        self.assertAlmostEqual(przyczyny["Binance: HTTP 451"]["czas_s"], 0.4)
        self.assertAlmostEqual(przyczyny["Binance: nieświeża"]["czas_s"], 1.6)

    def test_martwy_adres_nie_zjada_budzetu(self):
        proby = []

        class Gniazdo:
            def __init__(self, family, typ, proto):
                self.timeouts = []
                self.sa = None
                proby.append(self)

            def settimeout(self, value):
                self.timeouts.append(value)

            def connect(self, sa):
                self.sa = sa
                if sa[0] == "1.1.1.1":
                    raise TimeoutError("martwy adres")

            def close(self):
                pass

        oryginal_info = socket.getaddrinfo
        oryginal_socket = socket.socket

        def info(host, port, family=0, socktype=0, proto=0, flags=0):
            if family == socket.AF_INET:
                return [
                    (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.1.1.1", port)),
                    (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("2.2.2.2", port)),
                ]
            raise socket.gaierror("brak")

        socket.getaddrinfo = info
        socket.socket = Gniazdo
        stanowisko._ostatni_adres.pop("data-api.binance.vision", None)
        try:
            sock = stanowisko._gniazdo_tls("data-api.binance.vision", 443, stanowisko.TIMEOUT_BINANCE_S)
        finally:
            socket.getaddrinfo = oryginal_info
            socket.socket = oryginal_socket
        self.assertEqual(proby[0].sa[0], "1.1.1.1")
        self.assertLessEqual(proby[0].timeouts[0], stanowisko.LIMIT_ADRESU_S)
        self.assertEqual(proby[1].sa[0], "2.2.2.2")
        self.assertGreater(sock.timeouts[-1], stanowisko.LIMIT_ADRESU_S)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)

    def test_odrzuca_nan_i_nieskonczonosc_w_udziale_kwocie_i_cenie(self):
        ok = {"akcja": "KUP", "udzial": 0.1, "poslizg": 0.01, "stop": -0.05}
        for zly in (float("nan"), float("inf"), float("-inf")):
            self.assertFalse(tripwire({**ok, "udzial": zly})["ok"])
            self.assertFalse(tripwire({**ok, "poslizg": zly})["ok"])
            self.assertFalse(tripwire({**ok, "stop": zly})["ok"])
        self.assertTrue(math.isfinite(dobierz_udzial(float("nan"))))
        self.assertLessEqual(dobierz_udzial(float("inf")), MAX_UDZIAL)
        self.assertIsNone(stanowisko._liczba("NaN"))
        self.assertIsNone(stanowisko._liczba(float("inf")))
        self.assertIsNone(stanowisko._liczba(float("-inf")))
        for zly in ("NaN", "Infinity", "-Infinity", float("nan"), float("inf"), float("-inf"), 0, -1):
            with self.assertRaises(ValueError):
                parsuj_binance({"price": zly})
            with self.assertRaises(ValueError):
                parsuj_jupiter({SOL_MINT: {"usdPrice": zly}})
            with self.assertRaises(ValueError):
                parsuj_okx({"data": [{"last": zly}]})
            with self.assertRaises(ValueError):
                parsuj_kraken({"result": {"SOLUSD": {"c": [zly, "1"]}}})
        self.assertIsNone(luka_pul([
            {"price_usd": float("inf"), "plynnosc_usd": 20_000},
            {"price_usd": 10, "plynnosc_usd": 20_000},
        ]))
        teraz = 3000.0
        radar = ocen_radar({
            "Jupiter": {"cena": float("nan"), "pobrano": teraz, "blad": "", "nieudane": False},
            "Binance": {"cena": float("inf"), "pobrano": teraz, "blad": "", "nieudane": False},
            "OKX": {"cena": 100.0, "pobrano": teraz, "blad": "", "nieudane": False},
            "Kraken": {"cena": 100.0, "pobrano": teraz, "blad": "", "nieudane": False},
        }, teraz=teraz)
        self.assertFalse(radar["swieze"])
        self.assertIsNone(radar["luka"])
        self.assertIsNone(decyzja_luki(radar, _shield_bazowy(), 1000.0, teraz=teraz))
        wspolne = dict(
            akcja="KUP",
            sciezka=Path(self._tmp.name) / "nan.csv",
            shield=_shield_bazowy(),
            radar=_radar(100.0, (100.2, 100.2, 100.2)),
            czytaj_stan=False,
        )
        for udzial, kapital in ((float("nan"), 1000.0), (0.05, float("inf")), (float("inf"), 1000.0)):
            wiersz = zlecenie_probne(udzial=udzial, kapital=kapital, **wspolne)
            self.assertEqual(wiersz["status"], "ODRZUCONA")
            self.assertEqual(wiersz["wyslano_on_chain"], "nie")
            self.assertEqual(wiersz["udzial_kapitalu"], "0.0000")
            self.assertEqual(wiersz["kwota_usd"], "0.00")
            self.assertNotIn("nan", wiersz["udzial_kapitalu"].lower())
            self.assertNotIn("inf", wiersz["kwota_usd"].lower())

    def test_brak_poprzedniej_decyzji_nie_blokuje_pierwszej(self):
        radar = _radar(100.0, (102.0, 102.0, 102.0))
        pierwsza = decyzja_luki(radar, _shield_bazowy(), 1000.0, teraz=15.0)
        self.assertIsNotNone(pierwsza)
        self.assertEqual(pierwsza["status"], "ZATWIERDZONA_NIEWYSLANA")
        self.assertEqual(pierwsza["wyslano_on_chain"], "nie")
        self.assertIsNone(decyzja_luki(radar, _shield_bazowy(), 1000.0, teraz=15.0 + 119.0))
        kolejna = decyzja_luki(radar, _shield_bazowy(), 1000.0, teraz=15.0 + 120.0)
        self.assertIsNotNone(kolejna)
        self.assertEqual(kolejna["wyslano_on_chain"], "nie")
        odrzucona = decyzja_luki(radar, _shield_bazowy(), float("inf"), teraz=400.0)
        self.assertIsNotNone(odrzucona)
        self.assertEqual(odrzucona["status"], "ODRZUCONA")
        self.assertEqual(odrzucona["kwota_usd"], "0.00")

    def test_rownolegly_zapis_csv_ma_jeden_naglowek_i_cale_wiersze(self):
        sciezka = Path(self._tmp.name) / "rownolegly.csv"
        start = threading.Barrier(8)

        def praca(numer):
            start.wait()
            for krok in range(25):
                stanowisko.dopisz_dziennik({
                    "czas_utc": "2026-11-30T00:00:00+00:00",
                    "moneta": f"M{numer}",
                    "akcja": "KUP",
                    "udzial_kapitalu": "0.0500",
                    "kwota_usd": "50.00",
                    "poslizg_max": "0.0150",
                    "stop_loss": "-0.0500",
                    "status": "ZATWIERDZONA_NIEWYSLANA",
                    "wyslano_on_chain": "nie",
                    "uzasadnienie": f"wiersz-{numer}-{krok}",
                }, sciezka)

        watki = [threading.Thread(target=praca, args=(numer,)) for numer in range(8)]
        for watek in watki:
            watek.start()
        for watek in watki:
            watek.join()
        tekst = sciezka.read_text(encoding="utf-8")
        linie = tekst.splitlines()
        naglowek = ",".join(stanowisko.POLA_DZIENNIKA)
        self.assertEqual(linie[0], naglowek)
        self.assertEqual(linie.count(naglowek), 1)
        with sciezka.open(encoding="utf-8", newline="") as handle:
            wiersze = list(csv.DictReader(handle))
        self.assertEqual(len(wiersze), 200)
        self.assertEqual(
            sorted(wiersz["uzasadnienie"] for wiersz in wiersze),
            sorted(f"wiersz-{numer}-{krok}" for numer in range(8) for krok in range(25)),
        )
        self.assertTrue(all(wiersz["wyslano_on_chain"] == "nie" for wiersz in wiersze))
        self.assertTrue(all(len(wiersz) == len(stanowisko.POLA_DZIENNIKA) for wiersz in wiersze))

    def test_binance_jeden_budzet_na_dns_i_zapasowy_url(self):
        odebrane = []
        stanowisko._udane_url.pop("Binance", None)

        def otwieracz(url, timeout=1):
            odebrane.append((url, timeout))
            time.sleep(min(1.5, max(0.0, float(timeout))))
            raise TimeoutError(url)

        t0 = time.monotonic()
        wynik = stanowisko._pobierz_zrodlo(
            "Binance",
            stanowisko._BINANCE,
            "parsuj_binance",
            otwieracz,
            stanowisko.TIMEOUT_BINANCE_S,
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertGreaterEqual(len(odebrane), 1)
        self.assertLessEqual(odebrane[0][1], stanowisko.TIMEOUT_BINANCE_S + 0.05)
        if len(odebrane) > 1:
            self.assertLess(odebrane[1][1], odebrane[0][1])
            self.assertLess(odebrane[1][1], 1.3)
        self.assertLess(elapsed, stanowisko.TIMEOUT_BINANCE_S + 0.6)
        self.assertIn("Timeout", wynik["blad"])
        self.assertIsNone(wynik["cena"])

        koniec = threading.Event()
        wywolania = []
        skonczone = {"n": 0}
        oryginal_info = socket.getaddrinfo
        oryginal_socket = socket.socket
        klucze_proxy = (
            "http_proxy", "https_proxy", "all_proxy",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
        )
        poprzednie_proxy = {klucz: os.environ.get(klucz) for klucz in klucze_proxy}
        for klucz in klucze_proxy:
            os.environ[klucz] = "http://proxy.invalid:9"
        stanowisko._otwieracz_tls = None

        def info(host, port, family=0, socktype=0, proto=0, flags=0):
            wywolania.append(host)
            try:
                if family == socket.AF_INET6:
                    raise socket.gaierror("brak")
                if host == "data-api.binance.vision":
                    time.sleep(0.15)
                    return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("203.0.113.10", port))]
                if host == "api.binance.com":
                    koniec.wait(3.0)
                    return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("203.0.113.20", port))]
                raise AssertionError(host)
            finally:
                skonczone["n"] += 1

        class Gniazdo:
            def __init__(self, family, typ, proto):
                pass

            def settimeout(self, value):
                self.timeout = value

            def connect(self, sa):
                time.sleep(0.2)
                raise TimeoutError("polaczenie")

            def close(self):
                pass

        socket.getaddrinfo = info
        socket.socket = Gniazdo
        stanowisko._udane_url.pop("Binance", None)
        stanowisko._ostatni_adres.pop("data-api.binance.vision", None)
        stanowisko._ostatni_adres.pop("api.binance.com", None)
        try:
            t0 = time.monotonic()
            sieciowy = stanowisko._pobierz_zrodlo(
                "Binance",
                stanowisko._BINANCE,
                "parsuj_binance",
                stanowisko.pobierz_z_naglowkami,
                0.8,
            )
            elapsed = time.monotonic() - t0
        finally:
            koniec.set()
            czekaj = time.monotonic() + 1.0
            while skonczone["n"] < len(wywolania) and time.monotonic() < czekaj:
                time.sleep(0.01)
            socket.getaddrinfo = oryginal_info
            socket.socket = oryginal_socket
            for klucz, wartosc in poprzednie_proxy.items():
                if wartosc is None:
                    os.environ.pop(klucz, None)
                else:
                    os.environ[klucz] = wartosc
            stanowisko._otwieracz_tls = None
        self.assertLess(elapsed, 1.6)
        self.assertIn("api.binance.com", wywolania)
        self.assertIn("data-api.binance.vision", wywolania)
        self.assertNotIn("proxy.invalid", wywolania)
        self.assertIsNone(sieciowy["cena"])
        self.assertTrue(sieciowy["nieudane"])

    def test_harmonogram_jupiter_i_porownania_co_400ms_przy_wolnym_http(self):
        koniec = threading.Event()
        znaczniki = []
        przyrost = []
        stanowisko._cache.clear()
        stanowisko._nastepne.clear()
        stanowisko._inflight.clear()
        stanowisko._state["monety"] = []

        def otwieracz(url, timeout=1):
            przed = stanowisko._state["cykl"]
            znaczniki.append((time.monotonic(), url))
            granica = time.monotonic() + min(0.75, max(0.0, float(timeout)))
            while time.monotonic() < granica:
                if koniec.is_set():
                    raise TimeoutError("stop")
                time.sleep(0.05)
            przyrost.append(stanowisko._state["cykl"] - przed)
            if "jup.ag" in url:
                return {SOL_MINT: {"usdPrice": 100.0}}
            if "binance" in url:
                return {"price": "100"}
            if "okx.com" in url:
                return {"data": [{"last": "100"}]}
            if "kraken.com" in url:
                return {"result": {"SOLUSD": {"c": ["100", "1"]}}}
            raise AssertionError(url)

        przed = stanowisko._liczniki["porownania"]
        stanowisko.start(otwieracz=otwieracz, oceny=False)
        momenty = []
        ostatni = None
        try:
            granica = time.monotonic() + 2.6
            while time.monotonic() < granica:
                cykl = stanowisko._state["cykl"]
                if cykl != ostatni:
                    momenty.append(time.monotonic())
                    ostatni = cykl
                time.sleep(0.02)
        finally:
            koniec.set()
            stanowisko.stop()
            time.sleep(0.2)
            stanowisko._cache.clear()
        porownania = stanowisko._liczniki["porownania"] - przed
        self.assertGreaterEqual(porownania, 4)
        odstepy = [b - a for a, b in zip(momenty, momenty[1:])]
        self.assertGreaterEqual(len(odstepy), 3)
        srodek = sorted(odstepy)[len(odstepy) // 2]
        self.assertGreater(srodek, 0.25)
        self.assertLess(srodek, 0.6)
        self.assertTrue(any(delta >= 1 for delta in przyrost))
        jupiter = [moment for moment, url in znaczniki if "jup.ag" in url]
        self.assertGreaterEqual(len(jupiter), 1)
        self.assertLess(len(jupiter), porownania)
        if len(jupiter) >= 2:
            self.assertGreaterEqual(jupiter[1] - jupiter[0], stanowisko.INTERWAL_JUPITER_S - 0.25)
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)

    def test_fragmenty_odpowiedzi_i_kolejne_timeouty_dns(self):
        cialo = b'{"price":"101.25"}'
        przerwa = 0.08
        budzet = 0.45
        self.assertGreater(przerwa * len(cialo), 1.2)
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.LIMIT_DNS, 8)

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        srv.settimeout(3)
        port = srv.getsockname()[1]
        wyslane = {"n": 0}

        def serwer():
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            try:
                conn.settimeout(3)
                conn.recv(65536)
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Transfer-Encoding: chunked\r\n"
                    b"Connection: close\r\n\r\n"
                )
                for bajt in cialo:
                    time.sleep(przerwa)
                    conn.sendall(b"1\r\n" + bytes([bajt]) + b"\r\n")
                    wyslane["n"] += 1
                conn.sendall(b"0\r\n\r\n")
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
                srv.close()

        watek = threading.Thread(target=serwer, daemon=True)
        watek.start()
        cache = {klucz: dict(wartosc) for klucz, wartosc in stanowisko._cache.items()}
        nastepne = dict(stanowisko._nastepne)
        serie = dict(stanowisko._serie_429)
        ostatnie = dict(stanowisko._ostatnie_udane)
        liczniki = dict(stanowisko._liczniki)
        inflight = set(stanowisko._inflight)
        stara_pobrano = 50.0
        stanowisko._cache["Binance"] = {
            "zrodlo": "Binance",
            "cena": 77.0,
            "blad": "",
            "nieudane": False,
            "pobrano": stara_pobrano,
            "host": "data-api.binance.vision",
        }
        stanowisko._udane_url.pop("Binance", None)

        def fragmenty(url, timeout=1):
            del url, timeout
            koniec = getattr(stanowisko._watek_deadline, "koniec", None)
            if koniec is None:
                koniec = time.monotonic() + budzet
            polaczenie = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                polaczenie.request("GET", "/api/v3/ticker/price?symbol=SOLUSDT")
                odpowiedz = polaczenie.getresponse()
                surowe = stanowisko._odczytaj_odpowiedz(odpowiedz, koniec)
            finally:
                polaczenie.close()
            return json.loads(surowe.decode("utf-8"))

        try:
            t0 = time.monotonic()
            wynik = stanowisko._pobierz_zrodlo(
                "Binance",
                "https://data-api.binance.vision/api/v3/ticker/price?symbol=SOLUSDT",
                "parsuj_binance",
                fragmenty,
                budzet,
            )
            elapsed = time.monotonic() - t0
            self.assertIsNone(wynik["cena"])
            self.assertTrue(wynik["nieudane"])
            self.assertIn("deadline", wynik["blad"])
            self.assertNotIn("Connection reset", wynik["blad"])
            self.assertLess(elapsed, 1.0)
            self.assertGreater(elapsed, 0.3)
            self.assertLess(wyslane["n"], len(cialo))

            class _Gotowe:
                def result(self):
                    return wynik

            stanowisko._inflight.add("Binance")
            stanowisko._po_pobraniu("Binance", _Gotowe())
            self.assertEqual(stanowisko._cache["Binance"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Binance"]["pobrano"], stara_pobrano)
            self.assertNotEqual(stanowisko._cache["Binance"]["cena"], 101.25)

            def spozniony(url, timeout=1):
                del url
                time.sleep(max(0.0, float(timeout)) + 0.2)
                return {"price": "140.5"}

            stanowisko._cache["Binance"]["cena"] = 77.0
            stanowisko._cache["Binance"]["pobrano"] = stara_pobrano
            stanowisko._cache["Binance"]["nieudane"] = False
            stanowisko._cache["Binance"]["blad"] = ""
            pozno = stanowisko._pobierz_zrodlo(
                "Binance",
                stanowisko._BINANCE,
                "parsuj_binance",
                spozniony,
                0.2,
            )
            self.assertIsNone(pozno["cena"])
            self.assertTrue(pozno["nieudane"])
            self.assertIn("deadline", pozno["blad"])
            self.assertNotIn("rozłączenie", pozno["blad"])
            stanowisko._inflight.add("Binance")
            stanowisko._po_pobraniu("Binance", type("F", (), {"result": lambda self: pozno})())
            self.assertEqual(stanowisko._cache["Binance"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Binance"]["pobrano"], stara_pobrano)

            lewy, prawy = socket.socketpair()
            budzik = stanowisko._Budzik(lewy.fileno(), time.monotonic() + 0.2)
            try:
                lewy.settimeout(2)
                t_recv = time.monotonic()
                try:
                    dane = lewy.recv(16)
                except OSError:
                    dane = None
                self.assertLess(time.monotonic() - t_recv, 0.8)
                self.assertTrue(budzik.odpalony)
                self.assertFalse(dane)
            finally:
                budzik.anuluj()
                lewy.close()
                prawy.close()

            blokada = threading.Event()
            licznik = {"n": 0}
            oryginal_info = socket.getaddrinfo

            def info(host, port, family=0, socktype=0, proto=0, flags=0):
                del host, family, socktype, proto, flags
                licznik["n"] += 1
                blokada.wait(5)
                return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("203.0.113.9", port))]

            socket.getaddrinfo = info
            try:
                proby = stanowisko.LIMIT_DNS + 12
                bledy = 0
                for _ in range(proby):
                    try:
                        stanowisko._getaddrinfo_limit(
                            "quota.invalid", 443, socket.AF_INET, 0.08
                        )
                    except TimeoutError:
                        bledy += 1
                czekaj = time.monotonic() + 1.0
                while licznik["n"] < stanowisko.LIMIT_DNS and time.monotonic() < czekaj:
                    time.sleep(0.01)
                self.assertEqual(bledy, proby)
                self.assertEqual(licznik["n"], stanowisko.LIMIT_DNS)
                zywe = [
                    watek_dns for watek_dns in threading.enumerate()
                    if watek_dns.name.startswith("dns-quota.invalid") and watek_dns.is_alive()
                ]
                self.assertLessEqual(len(zywe), stanowisko.LIMIT_DNS)
                przed = licznik["n"]
                t_szybki = time.monotonic()
                with self.assertRaises(TimeoutError):
                    stanowisko._getaddrinfo_limit("quota.invalid", 443, socket.AF_INET, 1.0)
                self.assertLess(time.monotonic() - t_szybki, 0.1)
                self.assertEqual(licznik["n"], przed)
            finally:
                blokada.set()
                czekaj = time.monotonic() + 2.0
                while time.monotonic() < czekaj:
                    zywe = [
                        watek_dns for watek_dns in threading.enumerate()
                        if watek_dns.name.startswith("dns-") and watek_dns.is_alive()
                    ]
                    if not zywe:
                        break
                    time.sleep(0.01)
                socket.getaddrinfo = oryginal_info
                self.assertFalse(any(
                    watek_dns.name.startswith("dns-") and watek_dns.is_alive()
                    for watek_dns in threading.enumerate()
                ))
        finally:
            watek.join(timeout=2)
            stanowisko._cache.clear()
            stanowisko._cache.update(cache)
            stanowisko._nastepne.clear()
            stanowisko._nastepne.update(nastepne)
            stanowisko._serie_429.clear()
            stanowisko._serie_429.update(serie)
            stanowisko._ostatnie_udane.clear()
            stanowisko._ostatnie_udane.update(ostatnie)
            stanowisko._liczniki.clear()
            stanowisko._liczniki.update(liczniki)
            stanowisko._inflight.clear()
            stanowisko._inflight.update(inflight)

    def test_okx_1_4s_przechodzi_a_po_2_2s_nie_odswieza_cache(self):
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.timeout_pobrania("OKX"), 2.2)
        self.assertEqual(stanowisko.timeout_pobrania("Kraken"), stanowisko.TIMEOUT_POBRANIA_S)
        self.assertEqual(stanowisko.timeout_pobrania("Jupiter"), stanowisko.TIMEOUT_POBRANIA_S)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertLess(stanowisko.TIMEOUT_OKX_S, stanowisko.SWIEZOSC_S)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        url = "https://www.okx.com/api/v5/market/ticker?instId=SOL-USDT"
        odebrane = []

        def wolny(adres, timeout=1):
            odebrane.append(float(timeout))
            time.sleep(1.4)
            return {"data": [{"last": "101.5"}]}

        cache = {klucz: dict(wartosc) for klucz, wartosc in stanowisko._cache.items()}
        stara_pobrano = 40.0
        stanowisko._cache["OKX"] = {
            "zrodlo": "OKX",
            "cena": 80.0,
            "blad": "",
            "nieudane": False,
            "pobrano": stara_pobrano,
            "host": "www.okx.com",
        }
        try:
            t0 = time.monotonic()
            wynik = stanowisko._pobierz_zrodlo(
                "OKX", url, "parsuj_okx", wolny, stanowisko.timeout_pobrania("OKX")
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(len(odebrane), 1)
            self.assertAlmostEqual(odebrane[0], stanowisko.TIMEOUT_OKX_S, delta=0.05)
            self.assertGreater(elapsed, 1.3)
            self.assertLess(elapsed, stanowisko.TIMEOUT_OKX_S)
            self.assertAlmostEqual(wynik["cena"], 101.5)
            self.assertFalse(wynik["nieudane"])
            self.assertEqual(wynik["blad"], "")

            class _Gotowe:
                def __init__(self, wartosc):
                    self._wartosc = wartosc

                def result(self):
                    return self._wartosc

            stanowisko._inflight.add("OKX")
            stanowisko._po_pobraniu("OKX", _Gotowe(wynik))
            self.assertAlmostEqual(stanowisko._cache["OKX"]["cena"], 101.5)

            def za_pozno(adres, timeout=1):
                time.sleep(max(0.0, float(timeout)) + 0.08)
                return {"data": [{"last": "150"}]}

            stanowisko._cache["OKX"] = {
                "zrodlo": "OKX",
                "cena": 80.0,
                "blad": "",
                "nieudane": False,
                "pobrano": stara_pobrano,
                "host": "www.okx.com",
            }
            t1 = time.monotonic()
            pozno = stanowisko._pobierz_zrodlo(
                "OKX", url, "parsuj_okx", za_pozno, stanowisko.timeout_pobrania("OKX")
            )
            elapsed_pozno = time.monotonic() - t1
            self.assertIsNone(pozno["cena"])
            self.assertTrue(pozno["nieudane"])
            self.assertTrue(pozno["blad"].startswith("deadline:"))
            self.assertNotIn("Connection reset", pozno["blad"])
            self.assertNotIn("rozłączenie", pozno["blad"])
            self.assertGreater(elapsed_pozno, stanowisko.TIMEOUT_OKX_S)
            self.assertLess(elapsed_pozno, stanowisko.TIMEOUT_OKX_S + 0.6)
            stanowisko._inflight.add("OKX")
            stanowisko._po_pobraniu("OKX", _Gotowe(pozno))
            self.assertEqual(stanowisko._cache["OKX"]["cena"], 80.0)
            self.assertEqual(stanowisko._cache["OKX"]["pobrano"], stara_pobrano)
            self.assertEqual(
                stanowisko.klucz_przyczyny("OKX", pozno["blad"], 400, False),
                "OKX: deadline",
            )

            def reset(adres, timeout=1):
                del adres, timeout
                raise URLError(ConnectionResetError(104, "Connection reset by peer"))

            rozlaczenie = stanowisko._pobierz_zrodlo("OKX", url, "parsuj_okx", reset, 0.3)
            self.assertIn("rozłączenie", rozlaczenie["blad"])
            self.assertIn("URLError", rozlaczenie["blad"])
            self.assertIn("Connection reset", rozlaczenie["blad"])
            self.assertNotIn("deadline", rozlaczenie["blad"])
            self.assertEqual(
                stanowisko.klucz_przyczyny("OKX", rozlaczenie["blad"], 400, False),
                "OKX: rozłączenie",
            )
            eof = ssl.SSLEOFError("EOF occurred in violation of protocol (_ssl.c:1000)")
            self.assertIn("rozłączenie", stanowisko._blad_pobrania(eof))
            self.assertNotIn("deadline", stanowisko._blad_pobrania(eof))
            self.assertTrue(
                stanowisko._blad_pobrania(
                    stanowisko._KoniecCzasu("koniec czasu pobrania")
                ).startswith("deadline:")
            )
        finally:
            stanowisko._cache.clear()
            stanowisko._cache.update(cache)

    def test_jupiter_oddziela_reset_okna_od_bledu_pobrania(self):
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.ZAPAS_OKNA_S, 1.0)
        html = Path("app.py").read_text(encoding="utf-8")
        self.assertIn("Oczekiwanie na reset okna", html)
        self.assertIn("Błąd pobrania", html)
        self.assertIn("budzet.budzet_na_s ?? 0.5", html)

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        cache = {klucz: dict(wartosc) for klucz, wartosc in stanowisko._cache.items()}
        nastepne = dict(stanowisko._nastepne)
        try:
            sukces = {
                "zrodlo": "Jupiter",
                "cena": 100.0,
                "blad": "",
                "nieudane": False,
                "pobrano": time.monotonic(),
                "czas_utc": "2026-11-30T18:00:00+00:00",
                "reset_za": 6.0,
                "pozostalo": 0.0,
                "retry_after": None,
            }
            stanowisko._inflight.add("Jupiter")
            stanowisko._po_pobraniu("Jupiter", _Gotowe(sukces))
            budzet = stanowisko.budzet_jupiter()
            self.assertEqual(budzet["blad_pobrania"], "")
            self.assertGreater(budzet["oczekiwanie_reset_s"], 6)
            self.assertLess(budzet["oczekiwanie_reset_s"], 8)
            self.assertEqual(budzet["interwal_s"], 2.0)
            self.assertEqual(budzet["budzet_na_s"], 0.5)

            odmowa = {
                "zrodlo": "Jupiter",
                "cena": None,
                "blad": "HTTP 429",
                "nieudane": True,
                "pobrano": None,
                "reset_za": 3.0,
                "pozostalo": 0.0,
                "retry_after": 5.0,
            }
            stanowisko._inflight.add("Jupiter")
            stanowisko._po_pobraniu("Jupiter", _Gotowe(odmowa))
            budzet = stanowisko.budzet_jupiter()
            self.assertEqual(budzet["blad_pobrania"], "HTTP 429")
            self.assertGreater(budzet["oczekiwanie_reset_s"], 3)
            self.assertLess(budzet["oczekiwanie_reset_s"], 5)
            self.assertNotIn("HTTP 429", str(budzet["oczekiwanie_reset_s"]))

            deadline = {
                "zrodlo": "Jupiter",
                "cena": None,
                "blad": "deadline: koniec czasu pobrania",
                "nieudane": True,
                "pobrano": None,
                "reset_za": None,
                "pozostalo": None,
                "retry_after": None,
            }
            stanowisko._inflight.add("Jupiter")
            stanowisko._po_pobraniu("Jupiter", _Gotowe(deadline))
            budzet = stanowisko.budzet_jupiter()
            self.assertEqual(budzet["blad_pobrania"], "deadline: koniec czasu pobrania")
            self.assertIsNone(budzet["oczekiwanie_reset_s"])
            self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        finally:
            stanowisko._cache.clear()
            stanowisko._cache.update(cache)
            stanowisko._nastepne.clear()
            stanowisko._nastepne.update(nastepne)
            stanowisko._jupiter_reset_do = None

    def test_naglowki_https_deadline_a_wczesniejsze_rozlaczenie_zostaje(self):
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        katalog = Path(self._tmp.name) / "tls-naglowki"
        katalog.mkdir(exist_ok=True)
        cert = katalog / "cert.pem"
        klucz = katalog / "key.pem"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-keyout", str(klucz), "-out", str(cert),
                "-days", "1", "-nodes",
                "-subj", "/CN=localhost",
                "-addext", "subjectAltName=DNS:localhost",
            ],
            check=True,
            capture_output=True,
        )

        def kontekst():
            ctx = ssl.create_default_context(cafile=str(cert))
            if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:
                raise RuntimeError("weryfikacja TLS jest wymagana")
            return ctx

        oryginal = stanowisko._kontekst_tls
        stanowisko._kontekst_tls = kontekst
        stanowisko._otwieracz_tls = None
        cache = {klucz_cache: dict(wartosc) for klucz_cache, wartosc in stanowisko._cache.items()}
        stara_pobrano = 40.0

        def postaw(opoznienie):
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            srv.settimeout(4)
            port = srv.getsockname()[1]
            odebrano = threading.Event()

            def praca():
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(certfile=str(cert), keyfile=str(klucz))
                try:
                    polaczenie, _ = srv.accept()
                except OSError:
                    srv.close()
                    return
                tls = None
                try:
                    tls = ctx.wrap_socket(polaczenie, server_side=True)
                    tls.settimeout(3)
                    try:
                        tls.recv(65536)
                    except OSError:
                        pass
                    odebrano.set()
                    if opoznienie:
                        time.sleep(opoznienie)
                        try:
                            tls.sendall(
                                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                                b"Content-Length: 15\r\nConnection: close\r\n\r\n"
                                b'{"price":"150"}'
                            )
                        except OSError:
                            pass
                except OSError:
                    pass
                finally:
                    for gniazdo in (tls, polaczenie):
                        if gniazdo is None:
                            continue
                        try:
                            gniazdo.close()
                        except OSError:
                            pass
                    srv.close()

            watek = threading.Thread(target=praca, daemon=True)
            watek.start()
            return port, odebrano, watek

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            port, odebrano, watek = postaw(1.5)
            stanowisko._cache["Binance"] = {
                "zrodlo": "Binance",
                "cena": 77.0,
                "blad": "",
                "nieudane": False,
                "pobrano": stara_pobrano,
                "host": "localhost",
            }
            t0 = time.monotonic()
            wynik = stanowisko._pobierz_zrodlo(
                "Binance",
                f"https://localhost:{port}/api/v3/ticker/price?symbol=SOLUSDT",
                "parsuj_binance",
                stanowisko.pobierz_z_naglowkami,
                0.55,
            )
            elapsed = time.monotonic() - t0
            self.assertTrue(odebrano.wait(2))
            self.assertTrue(wynik["blad"].startswith("deadline:"))
            self.assertNotIn("rozłączenie", wynik["blad"])
            self.assertNotIn("Broken pipe", wynik["blad"])
            self.assertNotIn("Remote end closed", wynik["blad"])
            self.assertIsNone(wynik["cena"])
            self.assertGreater(elapsed, 0.4)
            self.assertLess(elapsed, 1.2)
            stanowisko._inflight.add("Binance")
            stanowisko._po_pobraniu("Binance", _Gotowe(wynik))
            self.assertEqual(stanowisko._cache["Binance"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Binance"]["pobrano"], stara_pobrano)
            watek.join(timeout=2)

            port, odebrano, watek = postaw(0)
            stanowisko._cache["Binance"] = {
                "zrodlo": "Binance",
                "cena": 77.0,
                "blad": "",
                "nieudane": False,
                "pobrano": stara_pobrano,
                "host": "localhost",
            }
            t1 = time.monotonic()
            rozlaczenie = stanowisko._pobierz_zrodlo(
                "Binance",
                f"https://localhost:{port}/api/v3/ticker/price?symbol=SOLUSDT",
                "parsuj_binance",
                stanowisko.pobierz_z_naglowkami,
                2.0,
            )
            elapsed_roz = time.monotonic() - t1
            self.assertTrue(odebrano.wait(2))
            self.assertTrue(rozlaczenie["blad"].startswith("rozłączenie:"))
            self.assertNotIn("deadline", rozlaczenie["blad"])
            self.assertIsNone(rozlaczenie["cena"])
            self.assertLess(elapsed_roz, 1.2)
            stanowisko._inflight.add("Binance")
            stanowisko._po_pobraniu("Binance", _Gotowe(rozlaczenie))
            self.assertEqual(stanowisko._cache["Binance"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Binance"]["pobrano"], stara_pobrano)
            watek.join(timeout=2)
        finally:
            stanowisko._kontekst_tls = oryginal
            stanowisko._otwieracz_tls = None
            stanowisko._cache.clear()
            stanowisko._cache.update(cache)

    def test_zapasowy_url_po_451_przekracza_wspolny_deadline(self):
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        stanowisko._udane_url.pop("Binance", None)
        stara_pobrano = 40.0
        cache = {klucz: dict(wartosc) for klucz, wartosc in stanowisko._cache.items()}
        wywolane = []

        def po_terminie(url, timeout=1):
            wywolane.append(url)
            if "data-api.binance.vision" in url:
                raise HTTPError(url, 451, "niedostepne", Message(), None)
            time.sleep(max(0.0, float(timeout)) + 0.08)
            return {"price": "150"}

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            stanowisko._cache["Binance"] = {
                "zrodlo": "Binance",
                "cena": 77.0,
                "blad": "",
                "nieudane": False,
                "pobrano": stara_pobrano,
                "host": "data-api.binance.vision",
            }
            t0 = time.monotonic()
            wynik = stanowisko._pobierz_zrodlo(
                "Binance",
                stanowisko._BINANCE,
                "parsuj_binance",
                po_terminie,
                0.35,
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(len(wywolane), 2)
            self.assertIn("api.binance.com", wywolane[1])
            self.assertTrue(wynik["blad"].startswith("deadline:"))
            self.assertNotIn("451", wynik["blad"])
            self.assertIsNone(wynik["cena"])
            self.assertGreater(elapsed, 0.35)
            self.assertLess(elapsed, 0.9)
            stanowisko._inflight.add("Binance")
            stanowisko._po_pobraniu("Binance", _Gotowe(wynik))
            self.assertEqual(stanowisko._cache["Binance"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Binance"]["pobrano"], stara_pobrano)

            def bez_czasu(url, timeout=1):
                if "api.binance.com" in url:
                    raise AssertionError(url)
                time.sleep(max(0.0, float(timeout)) + 0.02)
                raise HTTPError(url, 451, "niedostepne", Message(), None)

            stanowisko._udane_url.pop("Binance", None)
            stanowisko._cache["Binance"] = {
                "zrodlo": "Binance",
                "cena": 77.0,
                "blad": "",
                "nieudane": False,
                "pobrano": stara_pobrano,
                "host": "data-api.binance.vision",
            }
            brak_czasu = stanowisko._pobierz_zrodlo(
                "Binance",
                stanowisko._BINANCE,
                "parsuj_binance",
                bez_czasu,
                0.3,
            )
            self.assertTrue(brak_czasu["blad"].startswith("deadline:"))
            self.assertNotIn("451", brak_czasu["blad"])
            stanowisko._inflight.add("Binance")
            stanowisko._po_pobraniu("Binance", _Gotowe(brak_czasu))
            self.assertEqual(stanowisko._cache["Binance"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Binance"]["pobrano"], stara_pobrano)

            def reset(url, timeout=1):
                del timeout
                if "data-api.binance.vision" in url:
                    raise HTTPError(url, 451, "niedostepne", Message(), None)
                raise URLError(ConnectionResetError(104, "Connection reset by peer"))

            stanowisko._udane_url.pop("Binance", None)
            wczesnie = stanowisko._pobierz_zrodlo(
                "Binance",
                stanowisko._BINANCE,
                "parsuj_binance",
                reset,
                0.8,
            )
            self.assertTrue(wczesnie["blad"].startswith("rozłączenie:"))
            self.assertNotIn("deadline", wczesnie["blad"])
            self.assertNotIn("451", wczesnie["blad"])
            stanowisko._inflight.add("Binance")
            stanowisko._po_pobraniu("Binance", _Gotowe(wczesnie))
            self.assertEqual(stanowisko._cache["Binance"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Binance"]["pobrano"], stara_pobrano)
        finally:
            stanowisko._cache.clear()
            stanowisko._cache.update(cache)
            stanowisko._udane_url.pop("Binance", None)

    def test_etapy_pobrania_i_klasyfikacja_bledu(self):
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.LIMIT_DIAGNOSTYKI, 500)
        self.assertEqual(stanowisko.etap_przerwania("deadline: koniec czasu pobrania", "naglowki"), "naglowki")
        self.assertEqual(stanowisko.etap_przerwania("deadline: DNS lite-api.jup.ag", ""), "dns")
        self.assertEqual(stanowisko.etap_przerwania("rozłączenie: URLError: reset", ""), "rozłączenie")
        self.assertEqual(stanowisko.etap_przerwania("HTTP 451", ""), "http")
        self.assertEqual(stanowisko.etap_przerwania("deadline: koniec czasu pobrania", ""), "deadline")
        self.assertEqual(stanowisko.etap_przerwania("TimeoutError: url", ""), "timeout")
        html = Path("app.py").read_text(encoding="utf-8")
        self.assertIn("Diagnostyka pobierania", html)
        self.assertIn("nieświeżość podczas oczekiwania na reset", html)
        self.assertIn("Nakładanie", html)

        katalog = Path(self._tmp.name) / "tls-etapy"
        katalog.mkdir(exist_ok=True)
        cert = katalog / "cert.pem"
        klucz = katalog / "key.pem"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-keyout", str(klucz), "-out", str(cert),
                "-days", "1", "-nodes",
                "-subj", "/CN=localhost",
                "-addext", "subjectAltName=DNS:localhost",
            ],
            check=True,
            capture_output=True,
        )

        def kontekst():
            ctx = ssl.create_default_context(cafile=str(cert))
            if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:
                raise RuntimeError("weryfikacja TLS jest wymagana")
            return ctx

        oryginal_kontekst = stanowisko._kontekst_tls
        oryginal_info = socket.getaddrinfo
        stanowisko._kontekst_tls = kontekst
        stanowisko._otwieracz_tls = None

        def info(host, port, family=0, socktype=0, proto=0, flags=0):
            if family == socket.AF_INET6:
                raise socket.gaierror("brak")
            time.sleep(0.05)
            return oryginal_info(host, port, socket.AF_INET, socktype, proto, flags)

        def postaw(opoznienie_naglowkow, opoznienie_body):
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            srv.settimeout(4)
            port = srv.getsockname()[1]
            cialo = b'{"price":"101.25"}'

            def praca():
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(certfile=str(cert), keyfile=str(klucz))
                try:
                    polaczenie, _ = srv.accept()
                except OSError:
                    srv.close()
                    return
                tls = None
                try:
                    tls = ctx.wrap_socket(polaczenie, server_side=True)
                    tls.settimeout(3)
                    try:
                        tls.recv(65536)
                    except OSError:
                        pass
                    if opoznienie_naglowkow:
                        time.sleep(opoznienie_naglowkow)
                    if opoznienie_naglowkow == 0 and opoznienie_body == 0:
                        return
                    naglowek = (
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                        + f"Content-Length: {len(cialo)}\r\nConnection: close\r\n\r\n".encode()
                    )
                    tls.sendall(naglowek)
                    if opoznienie_body:
                        time.sleep(opoznienie_body)
                    tls.sendall(cialo)
                except OSError:
                    pass
                finally:
                    for gniazdo in (tls, polaczenie):
                        if gniazdo is None:
                            continue
                        try:
                            gniazdo.close()
                        except OSError:
                            pass
                    srv.close()

            watek = threading.Thread(target=praca, daemon=True)
            watek.start()
            return port, watek

        socket.getaddrinfo = info
        try:
            stanowisko._diagnostyka.clear()
            port, watek = postaw(0.08, 0.07)
            wynik = stanowisko._pobierz_zrodlo(
                "Binance",
                f"https://localhost:{port}/api/v3/ticker/price?symbol=SOLUSDT",
                "parsuj_binance",
                stanowisko.pobierz_z_naglowkami,
                2.0,
            )
            watek.join(timeout=2)
            self.assertAlmostEqual(wynik["cena"], 101.25)
            self.assertEqual(len(stanowisko._diagnostyka), 1)
            proba = stanowisko._diagnostyka[-1]
            self.assertTrue(proba["udane"])
            self.assertEqual(proba["etap"], "koniec")
            self.assertGreater(proba["dns_s"], 0.04)
            self.assertGreater(proba["tcp_s"], 0.0)
            self.assertGreater(proba["tls_s"], 0.0)
            self.assertGreater(proba["naglowki_s"], 0.06)
            self.assertGreater(proba["body_s"], 0.05)
            self.assertGreater(proba["uzyto_s"], proba["dns_s"] + proba["naglowki_s"])
            self.assertGreater(proba["zostalo_s"], 0.5)
            self.assertEqual(proba["budzet_s"], 2.0)

            stanowisko._diagnostyka.clear()
            port, watek = postaw(1.5, 0)
            t0 = time.monotonic()
            przerwane = stanowisko._pobierz_zrodlo(
                "Binance",
                f"https://localhost:{port}/api/v3/ticker/price?symbol=SOLUSDT",
                "parsuj_binance",
                stanowisko.pobierz_z_naglowkami,
                0.45,
            )
            elapsed = time.monotonic() - t0
            watek.join(timeout=2)
            self.assertTrue(przerwane["nieudane"])
            self.assertTrue(przerwane["blad"].startswith("deadline:"))
            self.assertIsNone(przerwane["cena"])
            proba = stanowisko._diagnostyka[-1]
            self.assertEqual(proba["etap"], "naglowki")
            self.assertFalse(proba["udane"])
            self.assertGreater(proba["uzyto_s"], 0.3)
            self.assertLess(proba["zostalo_s"], 0.15)
            self.assertGreater(proba["naglowki_s"], 0.2)
            self.assertLess(elapsed, 0.9)
            widok = stanowisko.widok_diagnostyki()
            self.assertEqual(widok["proby"], 1)
            self.assertEqual(widok["ostatnie_bledy"][0]["etap"], "naglowki")
            self.assertGreater(widok["ostatnie_bledy"][0]["uzyto_s"], 0.3)
            self.assertEqual(widok["ostatnie_bledy"][0]["zrodlo"], "Binance")

            def wiszace(host, port, family=0, socktype=0, proto=0, flags=0):
                del host, port, family, socktype, proto, flags
                time.sleep(1.5)
                raise socket.gaierror("wiszące DNS")

            socket.getaddrinfo = wiszace
            stanowisko._diagnostyka.clear()
            dns = stanowisko._pobierz_zrodlo(
                "OKX",
                "https://www.okx.com/api/v5/market/ticker?instId=SOL-USDT",
                "parsuj_okx",
                stanowisko.pobierz_z_naglowkami,
                0.25,
            )
            self.assertTrue(dns["blad"].startswith("deadline:"))
            self.assertIn("DNS", dns["blad"])
            proba = stanowisko._diagnostyka[-1]
            self.assertEqual(proba["etap"], "dns")
            self.assertGreater(proba["uzyto_s"], 0.2)
            self.assertLess(proba["zostalo_s"], 0.08)
            self.assertEqual(proba["zrodlo"], "OKX")
        finally:
            socket.getaddrinfo = oryginal_info
            stanowisko._kontekst_tls = oryginal_kontekst
            stanowisko._otwieracz_tls = None

        stanowisko._diagnostyka.clear()
        for numer in range(stanowisko.LIMIT_DIAGNOSTYKI + 1):
            stanowisko._watek_deadline.proba = stanowisko._ProbaPobrania(
                "Kraken", 0.9, time.monotonic(), time.monotonic() + 0.9
            )
            stanowisko._zapisz_probe({
                "cena": None,
                "blad": f"HTTP {numer}",
                "nieudane": True,
            })
        self.assertEqual(len(stanowisko._diagnostyka), stanowisko.LIMIT_DIAGNOSTYKI)
        self.assertNotEqual(stanowisko._diagnostyka[0]["blad"], "HTTP 0")
        self.assertTrue(stanowisko._diagnostyka[-1]["blad"].endswith(str(stanowisko.LIMIT_DIAGNOSTYKI)))
        self.assertEqual(stanowisko.widok_diagnostyki()["limit"], 500)
        self.assertEqual(stanowisko.widok_diagnostyki()["proby"], 500)

    def _zapisz_blad_proby(self, nazwa, blad, etap, uzyto):
        start = time.monotonic() - uzyto
        stanowisko._watek_deadline.proba = stanowisko._ProbaPobrania(
            nazwa, stanowisko.TIMEOUT_POBRANIA_S, start, start + stanowisko.TIMEOUT_POBRANIA_S
        )
        stanowisko._watek_deadline.proba.przerwany = etap
        try:
            stanowisko._zapisz_probe({
                "cena": None,
                "blad": blad,
                "nieudane": True,
            })
        finally:
            stanowisko._watek_deadline.proba = None

    def test_utrzymanie_blokady_osobno_od_wykonania_i_licznik_od_startu(self):
        """1448,5 s z pomiaru to czas blokady, nie suma wykonania żądań.

        Licznik od startu przeżywa obcięcie bufora 500 prób i rozdziela
        timeout, sieć nieosiągalną, zerwanie oraz odłożenie harmonogramem.
        """
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        self.assertEqual(
            stanowisko.rodzaj_bledu_pobrania("URLError: odłożone żądanie: harmonogram Jupiter"),
            "odlozone",
        )
        self.assertEqual(
            stanowisko.rodzaj_bledu_pobrania("URLError: [Errno 101] Network is unreachable"),
            "nieosiagalna",
        )
        self.assertEqual(
            stanowisko.rodzaj_bledu_pobrania("rozłączenie: URLError: Connection reset by peer"),
            "rozlaczenie",
        )
        self.assertEqual(
            stanowisko.rodzaj_bledu_pobrania("deadline: koniec czasu pobrania"),
            "timeout",
        )
        self.assertNotEqual(
            stanowisko.rodzaj_bledu_pobrania("URLError: odłożone żądanie: deadline"),
            "timeout",
        )

        self._zapisz_blad_proby(
            "Jupiter", "deadline: koniec czasu pobrania", "naglowki", 0.4
        )
        self._zapisz_blad_proby(
            "Binance", "URLError: [Errno 101] Network is unreachable", "tcp", 0.2
        )
        self._zapisz_blad_proby(
            "OKX", "rozłączenie: URLError: Connection reset by peer", "", 0.15
        )
        self._zapisz_blad_proby("Kraken", "OSError: nieznane", "", 0.05)
        self._zapisz_blad_proby("Jupiter", "deadline: DNS lite-api.jup.ag", "dns", 0.3)
        self._zapisz_blad_proby("Jupiter", "deadline: koniec czasu pobrania", "tls", 0.25)
        self._zapisz_blad_proby("Binance", "deadline: koniec czasu pobrania", "body", 0.1)

        proba = stanowisko._ProbaPobrania(
            "Jupiter", 0.9, time.monotonic(), time.monotonic() + 0.05
        )
        stanowisko._watek_deadline.proba = proba
        stanowisko._ostatnie_zadanie_jupiter = time.monotonic()
        with self.assertRaises(URLError):
            stanowisko._przed_wyslaniem(
                stanowisko._ostatnie_zadanie_jupiter,
                stanowisko.INTERWAL_JUPITER_S,
                proba.koniec,
                "harmonogram Jupiter",
            )
        self.assertEqual(proba.przerwany, "przed_wyslaniem")
        self.assertGreaterEqual(proba.przed_wyslaniem, 0.0)
        stanowisko._zapisz_probe({
            "cena": None,
            "blad": "URLError: odłożone żądanie: harmonogram Jupiter",
            "nieudane": True,
        })
        stanowisko._watek_deadline.proba = None

        widok = stanowisko.widok_diagnostyki()
        self.assertLessEqual(widok["proby"], stanowisko.LIMIT_DIAGNOSTYKI)
        od_startu = {item["zrodlo"]: item for item in widok["od_startu"]["zrodla"]}
        jupiter = od_startu["Jupiter"]
        self.assertEqual(jupiter["proby"], 4)
        self.assertEqual(jupiter["bledy"], 4)
        rodzaje = {item["rodzaj"]: item for item in jupiter["rodzaje"]}
        etapy = {item["etap"]: item for item in jupiter["etapy"]}
        self.assertEqual(rodzaje["timeout"]["liczba"], 3)
        self.assertEqual(rodzaje["odlozone"]["liczba"], 1)
        self.assertEqual(rodzaje["nieosiagalna"]["liczba"], 0)
        self.assertEqual(etapy["naglowki"]["liczba"], 1)
        self.assertEqual(etapy["dns"]["liczba"], 1)
        self.assertEqual(etapy["tls"]["liczba"], 1)
        self.assertEqual(etapy["przed_wyslaniem"]["liczba"], 1)
        self.assertEqual(etapy["nieznany"]["liczba"], 0)
        self.assertGreater(rodzaje["timeout"]["wykonanie_s"], 0.9)
        self.assertLess(rodzaje["timeout"]["wykonanie_s"], 1.2)
        binance = od_startu["Binance"]
        binance_rodzaje = {item["rodzaj"]: item for item in binance["rodzaje"]}
        binance_etapy = {item["etap"]: item for item in binance["etapy"]}
        self.assertEqual(binance_rodzaje["nieosiagalna"]["liczba"], 1)
        self.assertEqual(binance_etapy["tcp"]["liczba"], 1)
        self.assertEqual(binance_etapy["body"]["liczba"], 1)
        okx = od_startu["OKX"]
        okx_rodzaje = {item["rodzaj"]: item for item in okx["rodzaje"]}
        okx_etapy = {item["etap"]: item for item in okx["etapy"]}
        self.assertEqual(okx_rodzaje["rozlaczenie"]["liczba"], 1)
        self.assertEqual(okx_etapy["nieznany"]["liczba"], 1)
        kraken = od_startu["Kraken"]
        kraken_etapy = {item["etap"]: item for item in kraken["etapy"]}
        self.assertEqual(kraken_etapy["nieznany"]["liczba"], 1)

        for numer in range(stanowisko.LIMIT_DIAGNOSTYKI):
            self._zapisz_blad_proby("Kraken", f"HTTP {numer}", "naglowki", 0.0)
        po_obcieciu = {
            item["zrodlo"]: item
            for item in stanowisko.widok_diagnostyki()["od_startu"]["zrodla"]
        }
        self.assertEqual(len(stanowisko._diagnostyka), stanowisko.LIMIT_DIAGNOSTYKI)
        self.assertEqual(po_obcieciu["Kraken"]["proby"], stanowisko.LIMIT_DIAGNOSTYKI + 1)
        self.assertEqual(po_obcieciu["Kraken"]["bledy"], stanowisko.LIMIT_DIAGNOSTYKI + 1)
        self.assertEqual(po_obcieciu["Jupiter"]["bledy"], 4)

        pomiar = stanowisko.nowy_pomiar_swiezosci()
        komplet = {"Jupiter": True, "Binance": True, "OKX": True, "Kraken": True}
        nie = dict(komplet)
        nie["Jupiter"] = False
        stanowisko.dopisz_pomiar_swiezosci(pomiar, self._radar_stan(komplet), 0.0, "2026-12-10T12:00:00+00:00")
        stanowisko.dopisz_pomiar_swiezosci(
            pomiar,
            self._radar_stan(nie, blady={"Jupiter": "deadline: koniec czasu pobrania"}),
            0.4,
            "2026-12-10T12:00:00+00:00",
        )
        stanowisko.dopisz_pomiar_swiezosci(pomiar, self._radar_stan(komplet), 2.0, "2026-12-10T12:00:00+00:00")
        swiezosc = stanowisko.widok_pomiaru_swiezosci(pomiar, 2.0)
        przyczyna = next(
            item for item in swiezosc["wedlug_przyczyny"] if item["przyczyna"] == "Jupiter: deadline"
        )
        self.assertAlmostEqual(przyczyna["utrzymanie_s"], 1.6)
        self.assertAlmostEqual(przyczyna["czas_s"], 1.6)
        self.assertEqual(przyczyna["przerwy"], 1)
        self.assertNotAlmostEqual(przyczyna["utrzymanie_s"], rodzaje["timeout"]["wykonanie_s"])
        self.assertGreater(przyczyna["utrzymanie_s"], rodzaje["timeout"]["wykonanie_s"])

        oba = dict(komplet)
        oba["Jupiter"] = False
        oba["Binance"] = False
        tylko_wiek = dict(oba)
        stanowisko.dopisz_pomiar_swiezosci(
            pomiar,
            self._radar_stan(oba, blady={
                "Jupiter": "deadline: koniec czasu pobrania",
                "Binance": "URLError: [Errno 101] Network is unreachable",
            }),
            2.4,
            "2026-12-10T12:00:00+00:00",
        )
        stanowisko.dopisz_pomiar_swiezosci(pomiar, self._radar_stan(komplet), 3.2, "2026-12-10T12:00:00+00:00")
        stanowisko.dopisz_pomiar_swiezosci(
            pomiar, self._radar_stan(tylko_wiek), 3.6, "2026-12-10T12:00:00+00:00"
        )
        stanowisko.dopisz_pomiar_swiezosci(pomiar, self._radar_stan(komplet), 4.4, "2026-12-10T12:00:00+00:00")
        stanowisko.dopisz_pomiar_swiezosci(
            pomiar,
            self._radar_stan(nie, blady={"Jupiter": "deadline: koniec czasu pobrania"}),
            4.8,
            "2026-12-10T12:00:00+00:00",
        )
        stanowisko.dopisz_pomiar_swiezosci(pomiar, self._radar_stan(komplet), 5.2, "2026-12-10T12:00:00+00:00")
        row = stanowisko.widok_pomiaru_swiezosci(pomiar, 5.2)["rownoczesne"]
        self.assertAlmostEqual(row["bledy_s"], 0.8)
        self.assertEqual(row["bledy_otwarcia"], 1)
        self.assertAlmostEqual(row["nieswieze_s"], 1.6)
        zestaw = {item["zrodla"]: item for item in row["zestawienia"]}
        self.assertAlmostEqual(zestaw["Jupiter+Binance"]["utrzymanie_s"], 0.8)
        self.assertNotIn("Jupiter", zestaw)

        html = Path("app.py").read_text(encoding="utf-8")
        self.assertIn("Utrzymanie blokady liczy pętla 400 ms", html)
        self.assertIn("Od startu, poza ostatnimi", html)
        self.assertIn("oczekiwanie przed wysłaniem", html)
        self.assertIn("nieznany etap", html)
        self.assertIn("sieć nieosiągalna", html)
        self.assertIn("zerwanie połączenia", html)
        self.assertIn("odłożenie harmonogramem", html)
        self.assertIn("Równocześnie błędne źródła", html)
        self.assertIn("DRY_RUN", html)

    def test_timeout_urlerror_trafia_do_licznika_timeout(self):
        """URLError z timed out, timeoutem TLS i Errno 110 jest timeoutem.

        Tekst bierze się z prawdziwego wyjątku przez _blad_pobrania.
        Odłożenie „deadline” zostaje odłożeniem. Etap i czas wykonania zostają.
        """
        self.assertEqual(
            stanowisko.rodzaj_bledu_pobrania("URLError: timed out"),
            "timeout",
        )
        self.assertEqual(
            stanowisko.rodzaj_bledu_pobrania("URLError: The handshake operation timed out"),
            "timeout",
        )
        self.assertEqual(
            stanowisko.rodzaj_bledu_pobrania("URLError: ('tls handshake timeout',)"),
            "timeout",
        )
        self.assertEqual(
            stanowisko.rodzaj_bledu_pobrania("URLError: [Errno 110] Connection timed out"),
            "timeout",
        )
        self.assertEqual(
            stanowisko.rodzaj_bledu_pobrania("URLError: <urlopen error odłożone żądanie: deadline>"),
            "odlozone",
        )
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")

        przypadki = [
            (URLError(TimeoutError("timed out")), "tcp", 0.22),
            (URLError(socket.timeout("timed out")), "naglowki", 0.16),
            (URLError(TimeoutError("The handshake operation timed out")), "tls", 0.31),
            (URLError(ssl.SSLError("The handshake operation timed out")), "tls", 0.27),
            (URLError(ssl.SSLError("tls handshake timeout")), "tls", 0.19),
            (URLError(OSError(110, "Connection timed out")), "tcp", 0.18),
            (URLError(URLError(TimeoutError("timed out"))), "body", 0.11),
        ]
        for exc, etap, uzyto in przypadki:
            tekst = stanowisko._blad_pobrania(exc)
            self.assertTrue(tekst.startswith("URLError:"), tekst)
            self.assertNotIn("TimeoutError:", tekst)
            self.assertEqual(stanowisko.rodzaj_bledu_pobrania(tekst), "timeout", tekst)
            self._zapisz_blad_proby("Jupiter", tekst, etap, uzyto)
            self.assertEqual(stanowisko._diagnostyka[-1]["etap"], etap)
            self.assertGreater(stanowisko._diagnostyka[-1]["uzyto_s"], uzyto)
            self.assertLess(stanowisko._diagnostyka[-1]["uzyto_s"], uzyto + 0.05)

        odlozone_exc = URLError("odłożone żądanie: deadline")
        odlozone = stanowisko._blad_pobrania(odlozone_exc)
        self.assertIn("odłożone żądanie", odlozone)
        self.assertEqual(stanowisko.rodzaj_bledu_pobrania(odlozone), "odlozone")
        self._zapisz_blad_proby("Jupiter", odlozone, "przed_wyslaniem", 0.04)
        self.assertEqual(stanowisko._diagnostyka[-1]["etap"], "przed_wyslaniem")

        odmowa = stanowisko._blad_pobrania(URLError(OSError(111, "Connection refused")))
        self.assertIn("Errno 111", odmowa)
        self.assertEqual(stanowisko.rodzaj_bledu_pobrania(odmowa), "inny")

        jupiter = next(
            item for item in stanowisko.widok_diagnostyki()["od_startu"]["zrodla"]
            if item["zrodlo"] == "Jupiter"
        )
        rodzaje = {item["rodzaj"]: item for item in jupiter["rodzaje"]}
        etapy = {item["etap"]: item for item in jupiter["etapy"]}
        self.assertEqual(rodzaje["timeout"]["liczba"], len(przypadki))
        self.assertEqual(rodzaje["odlozone"]["liczba"], 1)
        self.assertEqual(rodzaje["inny"]["liczba"], 0)
        self.assertEqual(etapy["tcp"]["liczba"], 2)
        self.assertEqual(etapy["tls"]["liczba"], 3)
        self.assertEqual(etapy["naglowki"]["liczba"], 1)
        self.assertEqual(etapy["body"]["liczba"], 1)
        self.assertEqual(etapy["przed_wyslaniem"]["liczba"], 1)
        self.assertGreaterEqual(rodzaje["timeout"]["wykonanie_s"], 1.44)
        self.assertLess(rodzaje["timeout"]["wykonanie_s"], 1.44 + 0.35)
        self.assertGreaterEqual(etapy["tls"]["wykonanie_s"], 0.77)
        self.assertLess(etapy["tls"]["wykonanie_s"], 0.77 + 0.15)
        self.assertLess(rodzaje["odlozone"]["wykonanie_s"], 0.1)

    def test_jupiter_nakladanie_nieswiezosci_i_bledu_pobrania(self):
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        pomiar = stanowisko.nowy_pomiar_swiezosci()
        przed = stanowisko._liczniki["pobrania"]
        komplet = {"Jupiter": True, "Binance": True, "OKX": True, "Kraken": True}

        def krok(teraz, swieze, blady=None):
            radar = self._radar_stan(swieze, blady=blady)
            stanowisko.dopisz_pomiar_swiezosci(pomiar, radar, teraz, "2026-11-30T19:00:00+00:00")

        try:
            stanowisko._jupiter_reset_do = None
            krok(0.0, komplet)
            self.assertEqual(stanowisko.widok_pomiaru_swiezosci(pomiar, 0.0)["jupiter"]["nieswiezosc_reset_s"], 0.0)
            stanowisko._jupiter_reset_do = 10.0
            nie_jupiter = dict(komplet)
            nie_jupiter["Jupiter"] = False
            krok(0.4, nie_jupiter)
            krok(0.8, nie_jupiter)
            krok(1.2, nie_jupiter, {"Jupiter": "deadline: koniec czasu pobrania"})
            krok(2.0, komplet)
            widok = stanowisko.widok_pomiaru_swiezosci(pomiar, 2.0)
            jupiter = widok["jupiter"]
            self.assertAlmostEqual(jupiter["nieswiezosc_reset_s"], 1.6)
            self.assertAlmostEqual(jupiter["blad_pobrania_s"], 0.8)
            self.assertAlmostEqual(jupiter["nakladanie_s"], 0.8)
            self.assertLessEqual(jupiter["nakladanie_s"], jupiter["nieswiezosc_reset_s"])
            self.assertLessEqual(jupiter["nakladanie_s"], jupiter["blad_pobrania_s"])
            self.assertAlmostEqual(
                jupiter["nieswiezosc_reset_s"] - jupiter["nakladanie_s"],
                0.8,
            )

            stanowisko._jupiter_reset_do = None
            krok(2.4, nie_jupiter, {"Jupiter": "deadline: koniec czasu pobrania"})
            krok(2.8, komplet)
            jupiter = stanowisko.widok_pomiaru_swiezosci(pomiar, 2.8)["jupiter"]
            self.assertAlmostEqual(jupiter["blad_pobrania_s"], 1.2)
            self.assertAlmostEqual(jupiter["nakladanie_s"], 0.8)
            self.assertAlmostEqual(jupiter["nieswiezosc_reset_s"], 1.6)
            self.assertEqual(stanowisko._liczniki["pobrania"], przed)
        finally:
            stanowisko._jupiter_reset_do = None

    def test_wiek_od_odbioru_i_jeden_slot_nie_przekracza_progu(self):
        """Wiek liczy się od pobrano po odbiorze. Błąd nie rusza tego znacznika.

        Remaining 1 zostawia takt 2 s, więc odstęp mieści się w progu 2,5 s.
        Remaining 0 czeka reset plus 1 s i ten odstęp próg przekracza.
        """
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.ZAPAS_OKNA_S, 1.0)
        teraz = 80.0
        odebrane = {
            "zrodlo": "Jupiter",
            "cena": 101.0,
            "pobrano": teraz - 2.0,
            "blad": "",
            "nieudane": False,
        }
        swieza, wiek = stanowisko._do_sygnalu(odebrane, teraz)
        self.assertTrue(swieza)
        self.assertAlmostEqual(wiek, 2.0)
        za_progiem, wiek_po = stanowisko._do_sygnalu(odebrane, teraz + 0.6)
        self.assertFalse(za_progiem)
        self.assertAlmostEqual(wiek_po, 2.6)
        utrzymana = scal_kwotowanie(
            odebrane,
            {
                "cena": None,
                "blad": "URLError: odłożone żądanie: harmonogram Jupiter",
                "nieudane": True,
                "pobrano": teraz,
            },
        )
        self.assertEqual(utrzymana["cena"], 101.0)
        self.assertEqual(utrzymana["pobrano"], teraz - 2.0)
        zablokowana, wiek_bledu = stanowisko._do_sygnalu(utrzymana, teraz)
        self.assertFalse(zablokowana)
        self.assertAlmostEqual(wiek_bledu, 2.0)

        for pozostalo in (4, 3, 2, 1):
            czekanie, powod = stanowisko.plan_czekania(
                "Jupiter",
                {"blad": "", "pozostalo": pozostalo, "reset_za": 4.2},
                0,
            )
            self.assertEqual(czekanie, 2.0)
            self.assertEqual(powod, "harmonogram 2 s")
            self.assertLessEqual(czekanie, stanowisko.SWIEZOSC_S)
        self.assertIsNone(stanowisko._okno_resetu(
            "Jupiter",
            {"blad": "", "pozostalo": 1, "reset_za": 4.2},
        ))
        dlugi, powod_zera = stanowisko.plan_czekania(
            "Jupiter",
            {"blad": "", "pozostalo": 0, "reset_za": 4.2},
            0,
        )
        self.assertEqual(dlugi, 5.2)
        self.assertEqual(powod_zera, "brak wolnego slotu, x-ratelimit-reset plus zapas")
        self.assertGreater(dlugi, stanowisko.SWIEZOSC_S)
        self.assertAlmostEqual(
            stanowisko._okno_resetu(
                "Jupiter",
                {"blad": "", "pozostalo": 0, "reset_za": 4.2},
            ),
            5.2,
        )

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        nastepne = dict(stanowisko._nastepne)
        cache = {klucz: dict(wartosc) for klucz, wartosc in stanowisko._cache.items()}
        reset = stanowisko._jupiter_reset_do
        try:
            jeden = {
                "zrodlo": "Jupiter",
                "cena": 100.0,
                "blad": "",
                "nieudane": False,
                "pobrano": time.monotonic(),
                "czas_utc": "2026-12-08T12:00:00+00:00",
                "reset_za": 4.2,
                "pozostalo": 1,
                "retry_after": None,
            }
            stanowisko._nastepne["Jupiter"] = time.monotonic() + 2.0
            stanowisko._inflight.add("Jupiter")
            przed = time.monotonic()
            stanowisko._po_pobraniu("Jupiter", _Gotowe(jeden))
            self.assertLess(stanowisko._nastepne["Jupiter"] - przed, 2.5)
            self.assertIsNone(stanowisko._jupiter_reset_do)

            zero = dict(jeden)
            zero["pozostalo"] = 0
            zero["pobrano"] = time.monotonic()
            stanowisko._inflight.add("Jupiter")
            przed = time.monotonic()
            stanowisko._po_pobraniu("Jupiter", _Gotowe(zero))
            self.assertGreater(stanowisko._nastepne["Jupiter"] - przed, stanowisko.SWIEZOSC_S)
            self.assertAlmostEqual(stanowisko._jupiter_reset_do - przed, 5.2, delta=0.2)
        finally:
            stanowisko._nastepne.clear()
            stanowisko._nastepne.update(nastepne)
            stanowisko._cache.clear()
            stanowisko._cache.update(cache)
            stanowisko._inflight.discard("Jupiter")
            stanowisko._jupiter_reset_do = reset

        html = Path("app.py").read_text(encoding="utf-8")
        self.assertIn("Gdy brak wolnego slotu", html)
        self.assertIn("Harmonogram ", html)
        self.assertIn("Oczekiwanie na połączenie ", html)
        self.assertIn("Trwające pobranie ", html)
        self.assertIn("Nakładanie przyczyn ", html)
        self.assertIn("DRY_RUN", html)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")

    def test_przyczyny_nieswiezosci_jupiter_rozdzielaja_nakladanie(self):
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        swieze = stanowisko.flagi_przerwy_jupiter(True, "", 10.0, 1.0, True, "pobranie")
        self.assertFalse(any(swieze.values()))
        harmonogram = stanowisko.flagi_przerwy_jupiter(False, "", None, 1.0, False, "")
        self.assertEqual(
            [klucz for klucz, aktywny in harmonogram.items() if aktywny],
            ["harmonogram"],
        )
        reset_i_pobranie = stanowisko.flagi_przerwy_jupiter(
            False, "", 5.0, 1.0, True, "pobranie"
        )
        self.assertTrue(reset_i_pobranie["reset_limitu"])
        self.assertTrue(reset_i_pobranie["trwajace_pobranie"])
        self.assertFalse(reset_i_pobranie["harmonogram"])
        self.assertFalse(reset_i_pobranie["oczekiwanie_polaczenia"])
        blad_i_zamek = stanowisko.flagi_przerwy_jupiter(
            False, "deadline: koniec czasu oczekiwania na połączenie", None, 1.0, True, "polaczenie"
        )
        self.assertTrue(blad_i_zamek["blad_pobrania"])
        self.assertTrue(blad_i_zamek["oczekiwanie_polaczenia"])
        self.assertFalse(blad_i_zamek["trwajace_pobranie"])
        self.assertFalse(blad_i_zamek["harmonogram"])

        pomiar = stanowisko.nowy_pomiar_swiezosci()
        inflight = set(stanowisko._inflight)
        faza = stanowisko._jupiter_faza
        reset = stanowisko._jupiter_reset_do
        try:
            stanowisko._inflight.discard("Jupiter")
            stanowisko._jupiter_faza = ""
            stanowisko._jupiter_reset_do = None
            komplet = self._radar_stan(
                {"Jupiter": True, "Binance": True, "OKX": True, "Kraken": True}
            )
            nie = {"Jupiter": False, "Binance": True, "OKX": True, "Kraken": True}
            stanowisko.dopisz_pomiar_swiezosci(pomiar, komplet, 0.0, "2026-12-08T12:00:00+00:00")
            stanowisko.dopisz_pomiar_swiezosci(
                pomiar, self._radar_stan(nie), 0.4, "2026-12-08T12:00:00+00:00"
            )
            stanowisko._inflight.add("Jupiter")
            stanowisko._jupiter_faza = "polaczenie"
            stanowisko._jupiter_reset_do = 3.0
            stanowisko.dopisz_pomiar_swiezosci(
                pomiar,
                self._radar_stan(
                    nie,
                    blady={"Jupiter": "deadline: koniec czasu oczekiwania na połączenie"},
                ),
                0.8,
                "2026-12-08T12:00:00+00:00",
            )
            stanowisko._jupiter_faza = "pobranie"
            stanowisko.dopisz_pomiar_swiezosci(
                pomiar, self._radar_stan(nie), 1.2, "2026-12-08T12:00:00+00:00"
            )
            stanowisko._inflight.discard("Jupiter")
            stanowisko._jupiter_faza = ""
            stanowisko._jupiter_reset_do = None
            stanowisko.dopisz_pomiar_swiezosci(pomiar, komplet, 1.6, "2026-12-08T12:00:00+00:00")
            widok = stanowisko.widok_pomiaru_swiezosci(pomiar, 1.6)["jupiter"]
            self.assertAlmostEqual(widok["harmonogram_s"], 0.4)
            self.assertAlmostEqual(widok["oczekiwanie_uruchomienia_s"], 0.0)
            self.assertAlmostEqual(widok["oczekiwanie_polaczenia_s"], 0.4)
            self.assertAlmostEqual(widok["trwajace_pobranie_s"], 0.4)
            self.assertAlmostEqual(widok["nieznany_s"], 0.0)
            self.assertAlmostEqual(widok["nieswiezosc_reset_s"], 0.8)
            self.assertAlmostEqual(widok["blad_pobrania_s"], 0.4)
            self.assertAlmostEqual(widok["nakladanie_s"], 0.4)
            self.assertAlmostEqual(widok["nakladanie_przyczyn_s"], 0.8)
        finally:
            stanowisko._inflight.clear()
            stanowisko._inflight.update(inflight)
            stanowisko._jupiter_faza = faza
            stanowisko._jupiter_reset_do = reset

    def test_pusta_faza_w_locie_czeka_na_uruchomienie(self):
        """Zadanie w kolejce z pustą fazą nie jest trwającym pobraniem.

        Osobno: start wątku, blokada połączenia i pobranie już rozpoczęte.
        Faza spoza tej trójki albo faza bez zadania w locie jest nieznana
        i nie wchodzi do harmonogramu.
        """
        kolejka = stanowisko.flagi_przerwy_jupiter(False, "", None, 1.0, True, "")
        self.assertEqual(
            [klucz for klucz, aktywny in kolejka.items() if aktywny],
            ["oczekiwanie_uruchomienia"],
        )
        zamek = stanowisko.flagi_przerwy_jupiter(False, "", None, 1.0, True, "polaczenie")
        self.assertEqual(
            [klucz for klucz, aktywny in zamek.items() if aktywny],
            ["oczekiwanie_polaczenia"],
        )
        pobranie = stanowisko.flagi_przerwy_jupiter(False, "", None, 1.0, True, "pobranie")
        self.assertEqual(
            [klucz for klucz, aktywny in pobranie.items() if aktywny],
            ["trwajace_pobranie"],
        )
        obca = stanowisko.flagi_przerwy_jupiter(False, "", None, 1.0, True, "cos")
        self.assertTrue(obca["nieznany"])
        self.assertFalse(obca["harmonogram"])
        self.assertFalse(obca["trwajace_pobranie"])
        self.assertFalse(obca["oczekiwanie_uruchomienia"])
        zostawiona = stanowisko.flagi_przerwy_jupiter(False, "", None, 1.0, False, "pobranie")
        self.assertTrue(zostawiona["nieznany"])
        self.assertFalse(zostawiona["harmonogram"])
        self.assertFalse(zostawiona["trwajace_pobranie"])

        pomiar = stanowisko.nowy_pomiar_swiezosci()
        inflight = set(stanowisko._inflight)
        faza = stanowisko._jupiter_faza
        reset = stanowisko._jupiter_reset_do
        try:
            stanowisko._inflight.discard("Jupiter")
            stanowisko._jupiter_faza = ""
            stanowisko._jupiter_reset_do = None
            komplet = self._radar_stan(
                {"Jupiter": True, "Binance": True, "OKX": True, "Kraken": True}
            )
            nie = {"Jupiter": False, "Binance": True, "OKX": True, "Kraken": True}
            stanowisko.dopisz_pomiar_swiezosci(pomiar, komplet, 0.0, "2026-12-08T12:00:00+00:00")
            stanowisko._inflight.add("Jupiter")
            stanowisko._jupiter_faza = ""
            stanowisko.dopisz_pomiar_swiezosci(
                pomiar, self._radar_stan(nie), 0.4, "2026-12-08T12:00:00+00:00"
            )
            stanowisko._jupiter_faza = "polaczenie"
            stanowisko.dopisz_pomiar_swiezosci(
                pomiar, self._radar_stan(nie), 0.8, "2026-12-08T12:00:00+00:00"
            )
            stanowisko._jupiter_faza = "pobranie"
            stanowisko.dopisz_pomiar_swiezosci(
                pomiar, self._radar_stan(nie), 1.2, "2026-12-08T12:00:00+00:00"
            )
            stanowisko._inflight.discard("Jupiter")
            stanowisko._jupiter_faza = "pobranie"
            stanowisko.dopisz_pomiar_swiezosci(
                pomiar, self._radar_stan(nie), 1.6, "2026-12-08T12:00:00+00:00"
            )
            stanowisko._jupiter_faza = ""
            stanowisko.dopisz_pomiar_swiezosci(
                pomiar, self._radar_stan(nie), 2.0, "2026-12-08T12:00:00+00:00"
            )
            stanowisko._inflight.add("Jupiter")
            stanowisko._jupiter_faza = ""
            stanowisko._jupiter_reset_do = 10.0
            stanowisko.dopisz_pomiar_swiezosci(
                pomiar, self._radar_stan(nie), 2.4, "2026-12-08T12:00:00+00:00"
            )
            stanowisko._inflight.discard("Jupiter")
            stanowisko._jupiter_faza = ""
            stanowisko._jupiter_reset_do = None
            stanowisko.dopisz_pomiar_swiezosci(pomiar, komplet, 2.8, "2026-12-08T12:00:00+00:00")
            widok = stanowisko.widok_pomiaru_swiezosci(pomiar, 2.8)["jupiter"]
            self.assertAlmostEqual(widok["oczekiwanie_uruchomienia_s"], 0.8)
            self.assertAlmostEqual(widok["oczekiwanie_polaczenia_s"], 0.4)
            self.assertAlmostEqual(widok["trwajace_pobranie_s"], 0.4)
            self.assertAlmostEqual(widok["nieznany_s"], 0.4)
            self.assertAlmostEqual(widok["harmonogram_s"], 0.4)
            self.assertAlmostEqual(widok["nieswiezosc_reset_s"], 0.4)
            self.assertAlmostEqual(widok["nakladanie_przyczyn_s"], 0.4)
            self.assertAlmostEqual(widok["blad_pobrania_s"], 0.0)
        finally:
            stanowisko._inflight.clear()
            stanowisko._inflight.update(inflight)
            stanowisko._jupiter_faza = faza
            stanowisko._jupiter_reset_do = reset

        html = Path("app.py").read_text(encoding="utf-8")
        self.assertIn("Oczekiwanie na uruchomienie ", html)
        self.assertIn("Nieznany stan ", html)
        self.assertIn("DRY_RUN", html)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")

    def test_seria_zapytan_w_przesuwajacym_sie_oknie(self):
        """40 żądań w oknie 5/10 s, nie pojedyncze wartości remaining.

        Poprzednia reguła (remaining ≤ 1 czeka reset plus 1 s) zostawia
        co czwarty odstęp równy 5 s i nie używa piątego slotu. Bieżąca
        wysyła piąty slot w takcie 2 s. Pusty kubełek czeka 3 s tylko
        wtedy, gdy reset plus 1 s jest dłuższy od taktu.
        """
        limit = 5
        okno = 10.0
        liczba = 40

        def stary(pozostalo, reset_za):
            if pozostalo <= 1:
                return max(
                    stanowisko.INTERWAL_JUPITER_S,
                    reset_za + stanowisko.ZAPAS_OKNA_S,
                )
            return stanowisko.INTERWAL_JUPITER_S

        def biezacy(pozostalo, reset_za):
            czekanie, powod = stanowisko.plan_czekania(
                "Jupiter",
                {"blad": "", "pozostalo": pozostalo, "reset_za": reset_za},
                0,
            )
            zapas = reset_za + stanowisko.ZAPAS_OKNA_S
            if pozostalo >= 1 or zapas <= stanowisko.INTERWAL_JUPITER_S:
                self.assertEqual(powod, "harmonogram 2 s")
                self.assertLessEqual(czekanie, stanowisko.SWIEZOSC_S)
            else:
                self.assertEqual(powod, "brak wolnego slotu, x-ratelimit-reset plus zapas")
                self.assertGreater(czekanie, stanowisko.SWIEZOSC_S)
            return czekanie

        def przebieg(czekanie_fn):
            wyslania = []
            pobrania = []
            najwiecej = 0
            t_send = 0.0
            for _ in range(liczba):
                wyslania.append(t_send)
                w_oknie = [moment for moment in wyslania if t_send - okno < moment <= t_send]
                najwiecej = max(najwiecej, len(w_oknie))
                self.assertLessEqual(len(w_oknie), limit)
                pozostalo = limit - len(w_oknie)
                reset_za = (w_oknie[0] + okno) - t_send
                wait = czekanie_fn(pozostalo, reset_za)
                pobrania.append(t_send)
                if wait <= stanowisko.INTERWAL_JUPITER_S + 1e-9:
                    t_send = t_send + stanowisko.INTERWAL_JUPITER_S
                else:
                    t_send = t_send + wait
            return pobrania, najwiecej

        def przerwy(pobrania):
            liczba_przerw = 0
            czas = 0.0
            for wczesniej, pozniej in zip(pobrania, pobrania[1:]):
                odstep = pozniej - wczesniej
                if odstep > stanowisko.SWIEZOSC_S + 1e-9:
                    liczba_przerw += 1
                    czas += odstep - stanowisko.SWIEZOSC_S
            return liczba_przerw, czas

        po, sloty_po = przebieg(biezacy)
        przed, sloty_przed = przebieg(stary)
        self.assertEqual(sloty_po, 5)
        self.assertEqual(sloty_przed, 4)
        self.assertEqual(przerwy(przed), (9, 22.5))
        self.assertEqual(przerwy(po), (7, 3.5))
        self.assertAlmostEqual(przed[4] - przed[3], 5.0)
        self.assertAlmostEqual(po[4] - po[3], 2.0)
        self.assertAlmostEqual(po[5] - po[4], 3.0)
        self.assertAlmostEqual(przed[-1], 105.0)
        self.assertAlmostEqual(po[-1], 85.0)
        odstepy = [round(b - a, 6) for a, b in zip(po, po[1:])]
        self.assertEqual(odstepy.count(2.0), 32)
        self.assertEqual(odstepy.count(3.0), 7)
        self.assertNotIn(5.0, odstepy)

    def test_dns_bez_adresow_zapasowy_url_i_suma_etapow(self):
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_POBRANIA_S, 1.0)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.LIMIT_DIAGNOSTYKI, 500)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        oryginal_info = socket.getaddrinfo

        def brak_adresow(host, port, family=0, socktype=0, proto=0, flags=0):
            del host, port, family, socktype, proto, flags
            raise socket.gaierror("brak adresu")

        socket.getaddrinfo = brak_adresow
        stanowisko._otwieracz_tls = None
        try:
            dns = stanowisko._pobierz_zrodlo(
                "OKX",
                "https://www.okx.com/api/v5/market/ticker?instId=SOL-USDT",
                "parsuj_okx",
                stanowisko.pobierz_z_naglowkami,
                0.8,
            )
        finally:
            socket.getaddrinfo = oryginal_info
            stanowisko._otwieracz_tls = None
        self.assertTrue(dns["nieudane"])
        self.assertIn("brak adresu", dns["blad"])
        proba = stanowisko._diagnostyka[-1]
        self.assertEqual(proba["etap"], "dns")
        self.assertEqual(proba["naglowki_s"], 0.0)
        self.assertEqual(proba["tcp_s"], 0.0)
        self.assertEqual(proba["tls_s"], 0.0)
        self.assertEqual(proba["wczesniejsze"], [])
        self._assert_etapy_nie_nachodza(proba)

        katalog = Path(self._tmp.name) / "tls-kolejny"
        katalog.mkdir(exist_ok=True)
        cert = katalog / "cert.pem"
        klucz = katalog / "key.pem"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-keyout", str(klucz), "-out", str(cert),
                "-days", "1", "-nodes",
                "-subj", "/CN=localhost",
                "-addext", "subjectAltName=DNS:localhost",
            ],
            check=True,
            capture_output=True,
        )
        rezerwa = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        rezerwa.bind(("127.0.0.1", 0))
        port_tcp = rezerwa.getsockname()[1]
        rezerwa.close()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        srv.settimeout(3)
        port_tls = srv.getsockname()[1]

        def zamyka_tls():
            try:
                polaczenie, _ = srv.accept()
            except OSError:
                srv.close()
                return
            try:
                polaczenie.close()
            finally:
                srv.close()

        watek = threading.Thread(target=zamyka_tls, daemon=True)
        watek.start()

        def info(host, port, family=0, socktype=0, proto=0, flags=0):
            if family == socket.AF_INET6:
                raise socket.gaierror("brak")
            time.sleep(0.02)
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", port))]

        socket.getaddrinfo = info
        stanowisko._udane_url.pop("Binance", None)
        stanowisko._diagnostyka.clear()
        stanowisko._otwieracz_tls = None
        try:
            kolejny = stanowisko._pobierz_zrodlo(
                "Binance",
                (
                    f"https://tcp.etap.test:{port_tcp}/api/v3/ticker/price?symbol=SOLUSDT",
                    f"https://tls.etap.test:{port_tls}/api/v3/ticker/price?symbol=SOLUSDT",
                ),
                "parsuj_binance",
                stanowisko.pobierz_z_naglowkami,
                2.0,
            )
        finally:
            socket.getaddrinfo = oryginal_info
            stanowisko._otwieracz_tls = None
            stanowisko._udane_url.pop("Binance", None)
            try:
                srv.close()
            except OSError:
                pass
            watek.join(timeout=2)
        self.assertTrue(kolejny["nieudane"])
        proba = stanowisko._diagnostyka[-1]
        self.assertEqual(proba["etap"], "tls")
        self.assertEqual(len(proba["wczesniejsze"]), 1)
        self.assertEqual(proba["wczesniejsze"][0]["etap"], "tcp")
        self.assertIn("refused", proba["wczesniejsze"][0]["blad"].lower())
        self.assertNotIn("refused", proba["blad"].lower())
        self.assertGreater(proba["tcp_s"], 0.0)
        self.assertGreater(proba["tls_s"], 0.0)
        self.assertEqual(proba["naglowki_s"], 0.0)
        self._assert_etapy_nie_nachodza(proba)

        def kontekst():
            ctx = ssl.create_default_context(cafile=str(cert))
            if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:
                raise RuntimeError("weryfikacja TLS jest wymagana")
            return ctx

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        srv.settimeout(4)
        port = srv.getsockname()[1]

        def po_handshake():
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(cert), keyfile=str(klucz))
            try:
                polaczenie, _ = srv.accept()
            except OSError:
                srv.close()
                return
            tls = None
            try:
                tls = ctx.wrap_socket(polaczenie, server_side=True)
                tls.settimeout(2)
                try:
                    tls.recv(65536)
                except OSError:
                    pass
            except OSError:
                pass
            finally:
                for gniazdo in (tls, polaczenie):
                    if gniazdo is None:
                        continue
                    try:
                        gniazdo.close()
                    except OSError:
                        pass
                srv.close()

        watek = threading.Thread(target=po_handshake, daemon=True)
        watek.start()
        oryginal_send = http.client.HTTPConnection.send
        oryginal_kontekst = stanowisko._kontekst_tls

        def info_localhost(host, port, family=0, socktype=0, proto=0, flags=0):
            if family == socket.AF_INET6:
                raise socket.gaierror("brak")
            time.sleep(0.05)
            return oryginal_info(host, port, socket.AF_INET, socktype, proto, flags)

        def send(self, data):
            if self.sock is None:
                self.connect()
            raise BrokenPipeError(32, "Broken pipe")

        socket.getaddrinfo = info_localhost
        http.client.HTTPConnection.send = send
        stanowisko._kontekst_tls = kontekst
        stanowisko._otwieracz_tls = None
        stanowisko._diagnostyka.clear()
        try:
            wyslanie = stanowisko._pobierz_zrodlo(
                "Kraken",
                f"https://localhost:{port}/0/public/Ticker?pair=SOLUSD",
                "parsuj_kraken",
                stanowisko.pobierz_z_naglowkami,
                2.0,
            )
        finally:
            http.client.HTTPConnection.send = oryginal_send
            socket.getaddrinfo = oryginal_info
            stanowisko._kontekst_tls = oryginal_kontekst
            stanowisko._otwieracz_tls = None
            try:
                srv.close()
            except OSError:
                pass
            watek.join(timeout=2)
        self.assertTrue(wyslanie["nieudane"])
        self.assertTrue(wyslanie["blad"].startswith("rozłączenie:"))
        proba = stanowisko._diagnostyka[-1]
        self.assertEqual(proba["etap"], "naglowki")
        self.assertGreater(proba["dns_s"], 0.04)
        self.assertGreater(proba["tcp_s"], 0.0)
        self.assertGreater(proba["tls_s"], 0.0)
        self.assertGreater(proba["naglowki_s"], 0.0)
        self.assertLess(proba["naglowki_s"], proba["dns_s"])
        self._assert_etapy_nie_nachodza(proba)

    def _assert_etapy_nie_nachodza(self, proba):
        suma = (
            proba["dns_s"] + proba["tcp_s"] + proba["tls_s"]
            + proba["naglowki_s"] + proba["body_s"]
        )
        self.assertLessEqual(suma, proba["uzyto_s"] + 0.05)
        self.assertGreaterEqual(proba["uzyto_s"], 0.0)

    def test_ipv4_nie_czeka_na_wiszace_dns_ipv6(self):
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.LIMIT_DNS, 8)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        ctx = stanowisko._kontekst_tls()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

        class Gniazdo:
            def __init__(self, family, typ, proto):
                self.family = family
                self.sa = None
                self.timeouts = []

            def settimeout(self, value):
                self.timeouts.append(value)

            def connect(self, sa):
                self.sa = sa
                if sa[0] == "1.1.1.1":
                    time.sleep(0.05)
                    raise OSError("tcp ipv4")

            def close(self):
                pass

        oryginal_info = socket.getaddrinfo
        oryginal_socket = socket.socket
        rodziny = []

        def info(host, port, family=0, socktype=0, proto=0, flags=0):
            rodziny.append(family)
            if family == socket.AF_INET6 and host == "wiszace.example":
                time.sleep(1.2)
                return [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::1", port, 0, 0))]
            if family == socket.AF_INET and host == "tylko-v6.example":
                raise socket.gaierror("brak A")
            if family == socket.AF_INET and host == "po-tcp.example":
                return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.1.1.1", port))]
            if family == socket.AF_INET:
                return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("2.2.2.2", port))]
            if family == socket.AF_INET6:
                return [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::1", port, 0, 0))]
            raise AssertionError(family)

        socket.getaddrinfo = info
        socket.socket = Gniazdo
        stanowisko._ostatni_adres.pop("wiszace.example", None)
        stanowisko._ostatni_adres.pop("tylko-v6.example", None)
        stanowisko._ostatni_adres.pop("po-tcp.example", None)
        poprzednia = getattr(stanowisko._watek_deadline, "proba", None)
        try:
            rodziny.clear()
            t0 = time.monotonic()
            sock = stanowisko._gniazdo_tls("wiszace.example", 443, stanowisko.TIMEOUT_POBRANIA_S)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.4)
            self.assertEqual(sock.sa[0], "2.2.2.2")
            self.assertEqual(rodziny, [socket.AF_INET])
            self.assertNotIn(socket.AF_INET6, rodziny)

            rodziny.clear()
            t0 = time.monotonic()
            sock = stanowisko._gniazdo_tls("tylko-v6.example", 443, stanowisko.TIMEOUT_POBRANIA_S)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.4)
            self.assertEqual(sock.sa[0], "::1")
            self.assertEqual(rodziny, [socket.AF_INET, socket.AF_INET6])

            rodziny.clear()
            start = time.monotonic()
            stanowisko._watek_deadline.proba = stanowisko._ProbaPobrania(
                "Kraken", 0.9, start, start + 0.9
            )
            t0 = time.monotonic()
            sock = stanowisko._gniazdo_tls("po-tcp.example", 443, 0.9)
            elapsed = time.monotonic() - t0
            proba = stanowisko._watek_deadline.proba
            self.assertLess(elapsed, 0.7)
            self.assertEqual(sock.sa[0], "::1")
            self.assertEqual(rodziny, [socket.AF_INET, socket.AF_INET6])
            self.assertEqual(proba.przerwany, "")
            self.assertGreater(proba.tcp, 0.04)
            self.assertLess(proba.dns + proba.tcp + proba.tls + proba.naglowki + proba.body, elapsed + 0.05)
        finally:
            stanowisko._watek_deadline.proba = poprzednia
            socket.getaddrinfo = oryginal_info
            socket.socket = oryginal_socket
            for host in ("wiszace.example", "tylko-v6.example", "po-tcp.example"):
                stanowisko._ostatni_adres.pop(host, None)

    def test_ipv6_bez_trasy_nie_przeslania_timeoutu_ipv4(self):
        """Nieudane TCP IPv4, potem IPv6 bez trasy. Jeden deadline 2,2 s.

        Błąd IPv6 zostaje obok timeoutu IPv4, z rodziną i etapem connect.
        """
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.LIMIT_ADRESU_S, 0.8)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        oryginal_info = socket.getaddrinfo
        oryginal_socket = socket.socket
        proby = []

        def info(host, port, family=0, socktype=0, proto=0, flags=0):
            if host != "okx-rodzina.test":
                raise AssertionError(host)
            if family == socket.AF_INET:
                return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("203.0.113.10", port))]
            if family == socket.AF_INET6:
                return [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2001:db8::1", port, 0, 0))]
            raise AssertionError(family)

        class Gniazdo:
            def __init__(self, family, typ, proto):
                self.family = family
                self.timeouts = []

            def settimeout(self, value):
                self.timeouts.append(value)

            def connect(self, sa):
                proby.append((self.family, sa[0], self.timeouts[-1]))
                if self.family == socket.AF_INET:
                    time.sleep(0.2)
                    raise TimeoutError("timed out")
                if self.family == socket.AF_INET6:
                    raise OSError(101, "Network is unreachable")
                raise AssertionError(self.family)

            def close(self):
                pass

        socket.getaddrinfo = info
        socket.socket = Gniazdo
        stanowisko._otwieracz_tls = None
        stanowisko._ostatni_adres.pop("okx-rodzina.test", None)
        stanowisko._diagnostyka.clear()
        try:
            t0 = time.monotonic()
            wynik = stanowisko._pobierz_zrodlo(
                "OKX",
                "https://okx-rodzina.test/api/v5/market/ticker?instId=SOL-USDT",
                "parsuj_okx",
                stanowisko.pobierz_z_naglowkami,
                stanowisko.TIMEOUT_OKX_S,
            )
            elapsed = time.monotonic() - t0
        finally:
            socket.getaddrinfo = oryginal_info
            socket.socket = oryginal_socket
            stanowisko._otwieracz_tls = None
            stanowisko._ostatni_adres.pop("okx-rodzina.test", None)
        self.assertLess(elapsed, stanowisko.TIMEOUT_OKX_S)
        self.assertLess(elapsed, 1.2)
        self.assertEqual(
            [(item[0], item[1]) for item in proby],
            [(socket.AF_INET, "203.0.113.10"), (socket.AF_INET6, "2001:db8::1")],
        )
        self.assertEqual(len(proby), 2)
        self.assertLessEqual(proby[0][2], stanowisko.LIMIT_ADRESU_S)
        self.assertLessEqual(proby[1][2], stanowisko.LIMIT_ADRESU_S)
        self.assertGreater(proby[0][2], 0.0)
        self.assertGreater(proby[1][2], 0.0)
        self.assertLess(proby[1][2], stanowisko.TIMEOUT_OKX_S)
        self.assertIn("timed out", wynik["blad"])
        self.assertNotIn("unreachable", wynik["blad"].lower())
        self.assertEqual(stanowisko.rodzaj_bledu_pobrania(wynik["blad"]), "timeout")
        proba = stanowisko._diagnostyka[-1]
        self.assertEqual(proba["zrodlo"], "OKX")
        self.assertEqual(proba["etap"], "tcp")
        self.assertEqual(proba["rodzina"], "ipv4")
        self.assertIn("timed out", proba["blad"])
        self.assertEqual(len(proba["wczesniejsze"]), 1)
        drugi = proba["wczesniejsze"][0]
        self.assertEqual(drugi["rodzina"], "ipv6")
        self.assertEqual(drugi["etap"], "tcp")
        self.assertIn("Network is unreachable", drugi["blad"])
        self.assertIn("101", drugi["blad"])
        self.assertLessEqual(proba["uzyto_s"], stanowisko.TIMEOUT_OKX_S)
        widok = stanowisko.widok_diagnostyki()
        self.assertEqual(widok["ostatnie_bledy"][-1]["rodzina"], "ipv4")
        self.assertEqual(widok["ostatnie_bledy"][-1]["wczesniejsze"][0]["rodzina"], "ipv6")
        od_startu = {item["zrodlo"]: item for item in widok["od_startu"]["zrodla"]}
        rodzaje = {item["rodzaj"]: item for item in od_startu["OKX"]["rodzaje"]}
        etapy = {item["etap"]: item for item in od_startu["OKX"]["etapy"]}
        self.assertEqual(rodzaje["timeout"]["liczba"], 1)
        self.assertEqual(rodzaje["nieosiagalna"]["liczba"], 0)
        self.assertEqual(etapy["tcp"]["liczba"], 1)
        html = Path("app.py").read_text(encoding="utf-8")
        self.assertIn("wpis.rodzina", html)

    def test_ipv4_tcp_i_ipv6_dns_timeout_zachowuja_swoje_etapy(self):
        """Timeout TCP IPv4, potem timeout DNS IPv6. Główny rekord zostaje ipv4/tcp."""
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        oryginal_info = socket.getaddrinfo
        oryginal_socket = socket.socket
        rodziny = []
        connecty = []
        pusc_dns = threading.Event()

        def info(host, port, family=0, socktype=0, proto=0, flags=0):
            rodziny.append(family)
            if family == socket.AF_INET:
                return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("203.0.113.10", port))]
            if family == socket.AF_INET6:
                pusc_dns.wait(2.0)
                return [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2001:db8::1", port, 0, 0))]
            raise AssertionError(family)

        class Gniazdo:
            def __init__(self, family, typ, proto):
                self.family = family

            def settimeout(self, value):
                pass

            def connect(self, sa):
                connecty.append(self.family)
                time.sleep(0.12)
                raise TimeoutError("timed out")

            def close(self):
                pass

        socket.getaddrinfo = info
        socket.socket = Gniazdo
        stanowisko._otwieracz_tls = None
        stanowisko._ostatni_adres.pop("okx-etap.test", None)
        stanowisko._diagnostyka.clear()
        try:
            t0 = time.monotonic()
            wynik = stanowisko._pobierz_zrodlo(
                "OKX",
                "https://okx-etap.test/api/v5/market/ticker?instId=SOL-USDT",
                "parsuj_okx",
                stanowisko.pobierz_z_naglowkami,
                0.45,
            )
            elapsed = time.monotonic() - t0
        finally:
            pusc_dns.set()
            socket.getaddrinfo = oryginal_info
            socket.socket = oryginal_socket
            stanowisko._otwieracz_tls = None
            stanowisko._ostatni_adres.pop("okx-etap.test", None)
        self.assertLess(elapsed, stanowisko.TIMEOUT_OKX_S)
        self.assertLess(elapsed, 0.8)
        self.assertEqual(connecty, [socket.AF_INET])
        self.assertEqual(rodziny, [socket.AF_INET, socket.AF_INET6])
        self.assertIn("timed out", wynik["blad"])
        self.assertNotIn("DNS", wynik["blad"])
        proba = stanowisko._diagnostyka[-1]
        self.assertEqual(proba["budzet_s"], 0.45)
        self.assertEqual(proba["rodzina"], "ipv4")
        self.assertEqual(proba["etap"], "tcp")
        self.assertEqual(len(proba["wczesniejsze"]), 1)
        drugi = proba["wczesniejsze"][0]
        self.assertEqual(drugi["rodzina"], "ipv6")
        self.assertEqual(drugi["etap"], "dns")
        self.assertIn("DNS", drugi["blad"])
        self.assertLessEqual(proba["uzyto_s"], stanowisko.TIMEOUT_OKX_S)
        od_startu = {
            item["zrodlo"]: item
            for item in stanowisko.widok_diagnostyki()["od_startu"]["zrodla"]
        }
        etapy = {item["etap"]: item for item in od_startu["OKX"]["etapy"]}
        self.assertEqual(etapy["tcp"]["liczba"], 1)
        self.assertEqual(etapy["dns"]["liczba"], 0)

    def test_budzet_konczy_sie_przed_connect(self):
        """Po DNS zostaje za mało czasu. Connect nie startuje, etap to deadline."""
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        oryginal_info = socket.getaddrinfo
        oryginal_socket = socket.socket
        rodziny = []
        connecty = []

        def info(host, port, family=0, socktype=0, proto=0, flags=0):
            rodziny.append(family)
            if family != socket.AF_INET:
                raise AssertionError(family)
            time.sleep(0.36)
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("203.0.113.20", port))]

        class Gniazdo:
            def __init__(self, family, typ, proto):
                connecty.append(family)

            def settimeout(self, value):
                pass

            def connect(self, sa):
                raise AssertionError("connect po wyczerpaniu budżetu")

            def close(self):
                pass

        socket.getaddrinfo = info
        socket.socket = Gniazdo
        stanowisko._otwieracz_tls = None
        stanowisko._ostatni_adres.pop("okx-budzet.test", None)
        stanowisko._diagnostyka.clear()
        try:
            t0 = time.monotonic()
            wynik = stanowisko._pobierz_zrodlo(
                "OKX",
                "https://okx-budzet.test/api/v5/market/ticker?instId=SOL-USDT",
                "parsuj_okx",
                stanowisko.pobierz_z_naglowkami,
                0.40,
            )
            elapsed = time.monotonic() - t0
        finally:
            socket.getaddrinfo = oryginal_info
            socket.socket = oryginal_socket
            stanowisko._otwieracz_tls = None
            stanowisko._ostatni_adres.pop("okx-budzet.test", None)
        self.assertLess(elapsed, stanowisko.TIMEOUT_OKX_S)
        self.assertLess(elapsed, 0.7)
        self.assertEqual(connecty, [])
        self.assertEqual(rodziny, [socket.AF_INET])
        self.assertTrue(wynik["blad"].startswith("deadline:"))
        self.assertIn("koniec czasu", wynik["blad"])
        proba = stanowisko._diagnostyka[-1]
        self.assertEqual(proba["budzet_s"], 0.40)
        self.assertEqual(proba["rodzina"], "ipv4")
        self.assertEqual(proba["etap"], "deadline")
        self.assertEqual(proba["wczesniejsze"], [])
        self.assertEqual(proba["tcp_s"], 0.0)
        self.assertLessEqual(proba["uzyto_s"], stanowisko.TIMEOUT_OKX_S)

    def _certyfikat_localhost(self):
        katalog = Path(self._tmp.name) / "tls-binance-utrzymane"
        katalog.mkdir(exist_ok=True)
        cert = katalog / "cert.pem"
        klucz = katalog / "key.pem"
        if not cert.exists():
            subprocess.run(
                [
                    "openssl", "req", "-x509", "-newkey", "rsa:2048",
                    "-keyout", str(klucz), "-out", str(cert),
                    "-days", "1", "-nodes",
                    "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost",
                ],
                check=True,
                capture_output=True,
            )
        return cert, klucz

    def _kontekst_testu(self, cert):
        def kontekst():
            ctx = ssl.create_default_context(cafile=str(cert))
            if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:
                raise RuntimeError("weryfikacja TLS jest wymagana")
            return ctx
        return kontekst

    def _serwer_utrzymany(
        self,
        cert,
        klucz,
        opoznienie,
        zamknij_po_odpowiedzi,
        po_zadaniu=None,
        rodzaj="binance",
        zadania=None,
        bez_odpowiedzi_od=None,
        odbiory=None,
        opoznienie_tls=0,
        status=200,
        naglowki=None,
    ):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        srv.settimeout(5)
        port = srv.getsockname()[1]
        przyjecia = []
        ceny = []
        if zadania is None:
            zadania = []
        if odbiory is None:
            odbiory = []
        stop = threading.Event()
        otwarte = []

        def praca():
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(cert), keyfile=str(klucz))
            while not stop.is_set():
                try:
                    polaczenie, _adres = srv.accept()
                except OSError:
                    return
                otwarte.append(polaczenie)
                przyjecia.append(1)
                tls = None
                try:
                    if opoznienie_tls:
                        time.sleep(opoznienie_tls)
                    tls = ctx.wrap_socket(polaczenie, server_side=True)
                    otwarte.append(tls)
                    tls.settimeout(4)
                    buf = b""
                    while not stop.is_set():
                        while b"\r\n\r\n" not in buf:
                            blok = tls.recv(4096)
                            if not blok:
                                buf = b""
                                break
                            buf += blok
                        if b"\r\n\r\n" not in buf:
                            break
                        buf = buf.split(b"\r\n\r\n", 1)[1]
                        odbiory.append(time.monotonic())
                        zadania.append(1)
                        if po_zadaniu is not None:
                            po_zadaniu.set()
                        if bez_odpowiedzi_od is not None and len(zadania) == bez_odpowiedzi_od:
                            break
                        if opoznienie:
                            time.sleep(opoznienie)
                        cena = 100 + len(ceny) + 1
                        ceny.append(cena)
                        if rodzaj == "kraken":
                            cialo = (
                                '{"error":[],"result":{"SOLUSD":{"c":["%s","1"]}}}' % cena
                            ).encode()
                        elif rodzaj == "kraken-blad":
                            cialo = (
                                b'{"error":["EService:Unavailable"],'
                                b'"result":{"SOLUSD":{"c":["150","1"]}}}'
                            )
                        elif rodzaj == "jupiter":
                            cialo = (
                                '{"%s":{"usdPrice":"%s"}}' % (stanowisko.SOL_MINT, cena)
                            ).encode()
                        else:
                            cialo = ('{"price":"%s"}' % cena).encode()
                        kod = status() if callable(status) else status
                        if kod == 429:
                            linia = b"HTTP/1.1 429 Too Many Requests\r\n"
                        else:
                            linia = b"HTTP/1.1 200 OK\r\n"
                        dodatkowe = b""
                        pary = naglowki() if callable(naglowki) else (naglowki or {})
                        for nazwa, wartosc in pary.items():
                            dodatkowe += f"{nazwa}: {wartosc}\r\n".encode()
                        tls.sendall(
                            linia
                            + b"Content-Type: application/json\r\n"
                            + f"Content-Length: {len(cialo)}\r\n".encode()
                            + b"Connection: keep-alive\r\n"
                            + dodatkowe
                            + b"\r\n"
                            + cialo
                        )
                        if zamknij_po_odpowiedzi:
                            break
                except OSError:
                    pass
                finally:
                    for gniazdo in (tls, polaczenie):
                        if gniazdo is None:
                            continue
                        try:
                            gniazdo.close()
                        except OSError:
                            pass

        watek = threading.Thread(target=praca, daemon=True)
        watek.start()

        def zamknij():
            stop.set()
            for gniazdo in otwarte:
                try:
                    gniazdo.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    gniazdo.close()
                except OSError:
                    pass
            try:
                srv.close()
            except OSError:
                pass
            watek.join(timeout=1)

        return port, przyjecia, ceny, zamknij

    def _pobierz_binance_lokalnie(self, port, timeout):
        return stanowisko._pobierz_zrodlo(
            "Binance",
            f"https://localhost:{port}/api/v3/ticker/price?symbol=SOLUSDT",
            "parsuj_binance",
            stanowisko.pobierz_z_naglowkami,
            timeout,
        )

    def test_dwa_odczyty_binance_tym_samym_polaczeniem(self):
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_POBRANIA_S, 1.0)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.ZAPAS_OKNA_S, 1.0)
        self.assertEqual(stanowisko.LIMIT_DNS, 8)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        html = Path("app.py").read_text(encoding="utf-8")
        self.assertIn("ponownie użyte", html)
        self.assertIn("połączenia nowe", html)
        cert, klucz = self._certyfikat_localhost()
        oryginal = stanowisko._kontekst_tls
        stanowisko._kontekst_tls = self._kontekst_testu(cert)
        stanowisko._otwieracz_tls = None
        stanowisko._zamknij_utrzymane()
        port, przyjecia, ceny, zamknij = self._serwer_utrzymany(cert, klucz, 0, False)
        try:
            stanowisko._diagnostyka.clear()
            pierwszy = self._pobierz_binance_lokalnie(port, 2.2)
            drugi = self._pobierz_binance_lokalnie(port, 2.2)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            self.assertAlmostEqual(drugi["cena"], 102)
            self.assertEqual(len(przyjecia), 1)
            self.assertEqual(len(ceny), 2)
            proby = list(stanowisko._diagnostyka)
            self.assertEqual([item["polaczenie"] for item in proby], ["nowe", "ponowione"])
            self.assertGreater(proby[0]["tls_s"], 0)
            self.assertEqual(proby[1]["dns_s"], 0)
            self.assertEqual(proby[1]["tcp_s"], 0)
            self.assertEqual(proby[1]["tls_s"], 0)
            self.assertEqual(proby[1]["etap"], "koniec")
            binance = next(
                item for item in stanowisko.widok_diagnostyki()["wedlug_zrodla"]
                if item["zrodlo"] == "Binance"
            )
            self.assertEqual(binance["nowe"], 1)
            self.assertEqual(binance["ponowione"], 1)
            sloty = list(stanowisko._utrzymane.values())
            self.assertEqual(len(sloty), 1)
            self.assertIsNotNone(sloty[0].conn)

            wywolano = []

            def otwieracz(url, timeout=1):
                wywolano.append(url)
                return {"data": [{"last": "3"}]}

            okx = stanowisko._pobierz_zrodlo(
                "OKX", stanowisko._OKX, "parsuj_okx", otwieracz, 1
            )
            self.assertEqual(wywolano, [stanowisko._OKX])
            self.assertAlmostEqual(okx["cena"], 3)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "")
            self.assertEqual(stanowisko._diagnostyka[-1]["zrodlo"], "OKX")
        finally:
            zamknij()
            stanowisko._zamknij_utrzymane()
            stanowisko._kontekst_tls = oryginal
            stanowisko._otwieracz_tls = None

    def test_zamkniecie_polaczenia_binance_ma_jedno_ponowienie(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = stanowisko._kontekst_tls
        stanowisko._kontekst_tls = self._kontekst_testu(cert)
        stanowisko._otwieracz_tls = None
        stanowisko._zamknij_utrzymane()
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(cert, klucz, 0, True)
        try:
            stanowisko._diagnostyka.clear()
            pierwszy = self._pobierz_binance_lokalnie(port, 2.2)
            drugi = self._pobierz_binance_lokalnie(port, 2.2)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            self.assertAlmostEqual(drugi["cena"], 102)
            self.assertFalse(drugi["nieudane"])
            self.assertEqual(len(przyjecia), 2)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "nowe")
            self.assertTrue(stanowisko._diagnostyka[-1]["udane"])
        finally:
            zamknij()
            stanowisko._zamknij_utrzymane()
            stanowisko._kontekst_tls = oryginal
            stanowisko._otwieracz_tls = None

    def test_budzik_poprzedniego_pobrania_nie_zrywa_nastepnego(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = stanowisko._kontekst_tls
        stanowisko._kontekst_tls = self._kontekst_testu(cert)
        stanowisko._otwieracz_tls = None
        stanowisko._zamknij_utrzymane()
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(cert, klucz, 0, False)
        try:
            stanowisko._diagnostyka.clear()
            t0 = time.monotonic()
            pierwszy = self._pobierz_binance_lokalnie(port, 0.45)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            time.sleep(0.6)
            self.assertGreater(time.monotonic() - t0, 0.45)
            drugi = self._pobierz_binance_lokalnie(port, 1.5)
            self.assertAlmostEqual(drugi["cena"], 102)
            self.assertEqual(len(przyjecia), 1)
            self.assertEqual(
                [item["polaczenie"] for item in stanowisko._diagnostyka],
                ["nowe", "ponowione"],
            )
            self.assertEqual(stanowisko._diagnostyka[-1]["budzet_s"], 1.5)
            self.assertEqual(stanowisko._diagnostyka[0]["budzet_s"], 0.45)
        finally:
            zamknij()
            stanowisko._zamknij_utrzymane()
            stanowisko._kontekst_tls = oryginal
            stanowisko._otwieracz_tls = None

    def test_spozniona_odpowiedz_binance_nie_odswieza_cache(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = stanowisko._kontekst_tls
        stanowisko._kontekst_tls = self._kontekst_testu(cert)
        stanowisko._otwieracz_tls = None
        stanowisko._zamknij_utrzymane()
        cache = {klucz_cache: dict(wartosc) for klucz_cache, wartosc in stanowisko._cache.items()}
        stara_pobrano = 33.0
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(cert, klucz, 0.9, False)

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            stanowisko._cache["Binance"] = {
                "zrodlo": "Binance",
                "cena": 77.0,
                "blad": "",
                "nieudane": False,
                "pobrano": stara_pobrano,
                "host": "localhost",
            }
            t0 = time.monotonic()
            wynik = self._pobierz_binance_lokalnie(port, 0.4)
            elapsed = time.monotonic() - t0
            self.assertTrue(wynik["blad"].startswith("deadline:"))
            self.assertIsNone(wynik["cena"])
            self.assertGreater(elapsed, 0.25)
            self.assertLess(elapsed, 0.85)
            stanowisko._inflight.add("Binance")
            stanowisko._po_pobraniu("Binance", _Gotowe(wynik))
            self.assertEqual(stanowisko._cache["Binance"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Binance"]["pobrano"], stara_pobrano)
            slot = stanowisko._utrzymane.get(("localhost", port))
            self.assertIsNotNone(slot)
            self.assertIsNone(slot.conn)
            self.assertEqual(len(przyjecia), 1)
        finally:
            zamknij()
            stanowisko._cache.clear()
            stanowisko._cache.update(cache)
            stanowisko._zamknij_utrzymane()
            stanowisko._kontekst_tls = oryginal
            stanowisko._otwieracz_tls = None

    def test_rownolegle_odczyty_binance_zostaja_na_jednym_gniezdzie(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = stanowisko._kontekst_tls
        stanowisko._kontekst_tls = self._kontekst_testu(cert)
        stanowisko._otwieracz_tls = None
        stanowisko._zamknij_utrzymane()
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(cert, klucz, 0.2, False)
        wyniki = []
        bledy = []

        def praca():
            try:
                wyniki.append(self._pobierz_binance_lokalnie(port, 2.2))
            except Exception as exc:
                bledy.append(exc)

        pierwszy = threading.Thread(target=praca)
        drugi = threading.Thread(target=praca)
        try:
            pierwszy.start()
            drugi.start()
            pierwszy.join(3)
            drugi.join(3)
            self.assertFalse(pierwszy.is_alive())
            self.assertFalse(drugi.is_alive())
            self.assertEqual(bledy, [])
            self.assertEqual(sorted(item["cena"] for item in wyniki), [101, 102])
            self.assertEqual(len(przyjecia), 1)
            self.assertEqual(len(stanowisko._utrzymane), 1)
        finally:
            zamknij()
            stanowisko._zamknij_utrzymane()
            stanowisko._kontekst_tls = oryginal
            stanowisko._otwieracz_tls = None

    def test_oczekiwanie_na_zamek_binance_respektuje_deadline(self):
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.ZAPAS_OKNA_S, 1.0)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        cert, klucz = self._certyfikat_localhost()
        oryginal = stanowisko._kontekst_tls
        stanowisko._kontekst_tls = self._kontekst_testu(cert)
        stanowisko._otwieracz_tls = None
        stanowisko._zamknij_utrzymane()
        odebrano = threading.Event()
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(cert, klucz, 0.6, False, odebrano)
        wynik_pierwszego = {}

        def pierwszy():
            t0 = time.monotonic()
            wynik_pierwszego["wynik"] = self._pobierz_binance_lokalnie(port, 2.2)
            wynik_pierwszego["czas"] = time.monotonic() - t0

        watek = threading.Thread(target=pierwszy)
        try:
            watek.start()
            self.assertTrue(odebrano.wait(2))
            slot = stanowisko._utrzymane[("localhost", port)]
            zachowane = slot.conn
            self.assertIsNotNone(zachowane)
            self.assertTrue(slot.lock.locked())
            t1 = time.monotonic()
            drugi = self._pobierz_binance_lokalnie(port, 0.15)
            czekanie = time.monotonic() - t1
            self.assertTrue(drugi["blad"].startswith("deadline:"))
            self.assertIn("oczekiwania na połączenie", drugi["blad"])
            self.assertIsNone(drugi["cena"])
            self.assertGreater(czekanie, 0.1)
            self.assertLess(czekanie, 0.35)
            self.assertIs(slot.conn, zachowane)
            self.assertTrue(slot.lock.locked())
            watek.join(3)
            self.assertFalse(watek.is_alive())
            self.assertAlmostEqual(wynik_pierwszego["wynik"]["cena"], 101)
            self.assertFalse(wynik_pierwszego["wynik"]["nieudane"])
            self.assertGreater(wynik_pierwszego["czas"], 0.5)
            self.assertLess(wynik_pierwszego["czas"], 1.2)
            self.assertFalse(slot.lock.locked())
            trzeci = self._pobierz_binance_lokalnie(port, 2.2)
            self.assertAlmostEqual(trzeci["cena"], 102)
            self.assertEqual(trzeci["nieudane"], False)
            self.assertEqual(len(przyjecia), 1)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "ponowione")
            self.assertEqual(stanowisko._diagnostyka[-1]["zrodlo"], "Binance")
        finally:
            zamknij()
            watek.join(2)
            stanowisko._zamknij_utrzymane()
            stanowisko._kontekst_tls = oryginal
            stanowisko._otwieracz_tls = None

    def _pobierz_kraken_lokalnie(self, port, timeout):
        return stanowisko._pobierz_zrodlo(
            "Kraken",
            f"https://localhost:{port}/0/public/Ticker?pair=SOLUSD",
            "parsuj_kraken",
            stanowisko.pobierz_z_naglowkami,
            timeout,
        )

    def _wlacz_tls_testu(self, cert):
        oryginal = stanowisko._kontekst_tls
        stanowisko._kontekst_tls = self._kontekst_testu(cert)
        stanowisko._otwieracz_tls = None
        stanowisko._zamknij_utrzymane()
        stanowisko._ostatnie_zadanie_kraken = None
        stanowisko._ostatnie_zadanie_jupiter = None
        return oryginal

    def _wylacz_tls_testu(self, oryginal, zamknij):
        zamknij()
        stanowisko._zamknij_utrzymane()
        stanowisko._kontekst_tls = oryginal
        stanowisko._otwieracz_tls = None
        stanowisko._ostatnie_zadanie_kraken = None
        stanowisko._ostatnie_zadanie_jupiter = None

    def test_dwa_odczyty_kraken_tym_samym_polaczeniem(self):
        self.assertEqual(stanowisko.timeout_pobrania("Kraken"), 0.9)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.INTERWAL_POBRANIA_S, 1.0)
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.ZAPAS_OKNA_S, 1.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        port, przyjecia, ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="kraken"
        )
        try:
            stanowisko._diagnostyka.clear()
            t0 = time.monotonic()
            pierwszy = self._pobierz_kraken_lokalnie(port, 0.4)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            time.sleep(1.05)
            self.assertGreater(time.monotonic() - t0, 1.0)
            drugi = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertAlmostEqual(drugi["cena"], 102)
            self.assertFalse(drugi["nieudane"])
            self.assertEqual(len(przyjecia), 1)
            self.assertEqual(len(ceny), 2)
            proby = [item for item in stanowisko._diagnostyka if item["zrodlo"] == "Kraken"]
            self.assertEqual([item["polaczenie"] for item in proby], ["nowe", "ponowione"])
            self.assertEqual(proby[0]["budzet_s"], 0.4)
            self.assertEqual(proby[1]["budzet_s"], 0.9)
            self.assertGreater(proby[0]["tls_s"], 0)
            self.assertEqual(proby[1]["dns_s"], 0)
            self.assertEqual(proby[1]["tcp_s"], 0)
            self.assertEqual(proby[1]["tls_s"], 0)
            self.assertEqual(proby[1]["etap"], "koniec")
            kraken = next(
                item for item in stanowisko.widok_diagnostyki()["wedlug_zrodla"]
                if item["zrodlo"] == "Kraken"
            )
            self.assertEqual(kraken["nowe"], 1)
            self.assertEqual(kraken["ponowione"], 1)
            self.assertEqual(len(stanowisko._utrzymane), 1)
            self.assertIsNotNone(next(iter(stanowisko._utrzymane.values())).conn)

            wywolano = []

            def otwieracz(url, timeout=1):
                wywolano.append(url)
                return {"data": [{"last": "3"}]}

            okx = stanowisko._pobierz_zrodlo(
                "OKX", stanowisko._OKX, "parsuj_okx", otwieracz, 0.9
            )
            self.assertEqual(wywolano, [stanowisko._OKX])
            self.assertAlmostEqual(okx["cena"], 3)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "")
            self.assertEqual(stanowisko._diagnostyka[-1]["zrodlo"], "OKX")
            jupiter = stanowisko._pobierz_zrodlo(
                "Jupiter",
                "https://lite-api.jup.ag/price/v3?ids=sol",
                "parsuj_jupiter",
                lambda url, timeout=1: {stanowisko.SOL_MINT: {"usdPrice": 4}},
                0.9,
            )
            self.assertAlmostEqual(jupiter["cena"], 4)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "")
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_czekanie_przed_wyslaniem_kraken_zuzywa_jeden_deadline(self):
        """Start cyklu jest wcześniejszy niż slot wysłania. Czekanie siedzi w 0,9 s."""
        self.assertEqual(stanowisko.INTERWAL_POBRANIA_S, 1.0)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.timeout_pobrania("Kraken"), 0.9)
        teraz = time.monotonic()
        ostatnie = teraz - 0.70
        koniec = teraz + 0.90
        proba = stanowisko._ProbaPobrania("Kraken", 0.9, teraz, koniec)
        stanowisko._watek_deadline.proba = proba
        try:
            t0 = time.monotonic()
            stanowisko._przed_wyslaniem(
                ostatnie, stanowisko.INTERWAL_POBRANIA_S, koniec, "limit żądań Kraken"
            )
            trwalo = time.monotonic() - t0
        finally:
            stanowisko._watek_deadline.proba = None
        self.assertGreaterEqual(trwalo, 0.25)
        self.assertLess(trwalo, 0.50)
        self.assertGreaterEqual(proba.przed_wyslaniem, 0.25)
        self.assertLess(proba.przed_wyslaniem, 0.50)
        rozklad = stanowisko.rozklad_budzetu({
            "dns_s": 0.02,
            "tcp_s": 0.03,
            "tls_s": 0.05,
            "przed_wyslaniem_s": proba.przed_wyslaniem,
            "budzet_s": 0.9,
        })
        self.assertAlmostEqual(
            rozklad["przed_odpowiedzia_s"],
            0.10 + proba.przed_wyslaniem,
            places=6,
        )
        self.assertAlmostEqual(
            rozklad["zostalo_na_odpowiedz_s"],
            0.9 - rozklad["przed_odpowiedzia_s"],
            places=6,
        )
        self.assertLess(rozklad["zostalo_na_odpowiedz_s"], 0.60)
        self.assertGreater(
            1.2 - rozklad["przed_odpowiedzia_s"],
            rozklad["zostalo_na_odpowiedz_s"],
        )

        teraz = time.monotonic()
        proba = stanowisko._ProbaPobrania("Kraken", 0.9, teraz, teraz + 0.9)
        stanowisko._watek_deadline.proba = proba
        try:
            t0 = time.monotonic()
            with self.assertRaises(stanowisko.URLError) as podniesiony:
                stanowisko._przed_wyslaniem(
                    teraz, stanowisko.INTERWAL_POBRANIA_S, teraz + 0.9, "limit żądań Kraken"
                )
            trwalo = time.monotonic() - t0
        finally:
            stanowisko._watek_deadline.proba = None
        self.assertLess(trwalo, 0.05)
        self.assertIn("odłożone żądanie", str(podniesiony.exception))
        self.assertEqual(proba.przerwany, "przed_wyslaniem")
        self.assertLess(proba.przed_wyslaniem, 0.05)

    def test_wariant_deadline_kraken_1_2_nie_rusza_pozostalych(self):
        os.environ["KRAKEN_DEADLINE_S"] = "1,2"
        try:
            self.assertEqual(stanowisko.timeout_kraken(), 1.2)
            self.assertEqual(stanowisko.timeout_pobrania("Kraken"), 1.2)
            self.assertEqual(stanowisko.timeout_pobrania("Jupiter"), 0.9)
            self.assertEqual(stanowisko.timeout_pobrania("Binance"), 2.2)
            self.assertEqual(stanowisko.timeout_pobrania("OKX"), 2.2)
            self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
            self.assertEqual(stanowisko.TIMEOUT_OHLC_S, 2.2)
            self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
            self.assertEqual(stanowisko.INTERWAL_POBRANIA_S, 1.0)
            self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
            os.environ["KRAKEN_DEADLINE_S"] = "2.2"
            with self.assertRaises(ValueError):
                stanowisko.timeout_kraken()
            os.environ["KRAKEN_DEADLINE_S"] = "1.2"

            class Pula:
                def __init__(self):
                    self.zadania = []

                def submit(self, fn, *args):
                    self.zadania.append((fn, args))

                    class Przyszlosc:
                        def add_done_callback(self, callback):
                            return None

                    return Przyszlosc()

            pula = Pula()
            poprzednia_pula = stanowisko._pool
            inflight = set(stanowisko._inflight)
            nastepne = dict(stanowisko._nastepne)
            liczniki = dict(stanowisko._liczniki)
            try:
                stanowisko._pool = pula
                stanowisko._inflight.clear()
                teraz = time.monotonic()
                for nazwa, _url, _parser in stanowisko.SPECYFIKACJE:
                    stanowisko._nastepne[nazwa] = teraz + 100
                stanowisko._nastepne["Kraken"] = teraz - 1
                stanowisko._start_due(lambda *args, **kwargs: None)
                self.assertEqual(len(pula.zadania), 1)
                fn, args = pula.zadania[0]
                self.assertIs(fn, stanowisko._pobierz_zrodlo)
                self.assertEqual(args[0], "Kraken")
                self.assertEqual(args[4], 1.2)
                self.assertAlmostEqual(stanowisko._nastepne["Kraken"] - teraz, 1.0, delta=0.05)
            finally:
                stanowisko._pool = poprzednia_pula
                stanowisko._inflight.clear()
                stanowisko._inflight.update(inflight)
                stanowisko._nastepne.clear()
                stanowisko._nastepne.update(nastepne)
                stanowisko._liczniki.clear()
                stanowisko._liczniki.update(liczniki)

            widziane = []

            def otwieracz(url, timeout=1):
                widziane.append(timeout)
                return {"result": {"SOLUSD": {"c": ["80"]}}}

            wynik = stanowisko._pobierz_zrodlo(
                "Kraken",
                "https://kraken-budzet.test/0/public/Ticker?pair=SOLUSD",
                "parsuj_kraken",
                otwieracz,
                stanowisko.timeout_pobrania("Kraken"),
            )
            self.assertAlmostEqual(wynik["cena"], 80)
            self.assertFalse(wynik["nieudane"])
            self.assertEqual(len(widziane), 1)
            self.assertGreater(widziane[0], 1.0)
            self.assertLessEqual(widziane[0], 1.2)
            self.assertEqual(stanowisko._diagnostyka[-1]["budzet_s"], 1.2)
            self.assertEqual(stanowisko._diagnostyka[-1]["zrodlo"], "Kraken")
        finally:
            os.environ.pop("KRAKEN_DEADLINE_S", None)
        self.assertEqual(stanowisko.timeout_pobrania("Kraken"), 0.9)

    def test_spozniona_odpowiedz_kraken_nie_odswieza_ceny(self):
        stara = {
            "zrodlo": "Kraken",
            "cena": 10.0,
            "pobrano": 5.0,
            "blad": "",
            "nieudane": False,
        }

        def otwieracz(url, timeout=1):
            time.sleep(max(0.0, float(timeout)) + 0.05)
            return {"result": {"SOLUSD": {"c": ["99"]}}}

        wynik = stanowisko._pobierz_zrodlo(
            "Kraken",
            "https://kraken-pozno.test/0/public/Ticker?pair=SOLUSD",
            "parsuj_kraken",
            otwieracz,
            0.12,
        )
        self.assertTrue(wynik["nieudane"])
        self.assertIsNone(wynik["cena"])
        self.assertTrue(str(wynik["blad"]).startswith("deadline:"))
        scalona = stanowisko.scal_kwotowanie(stara, wynik)
        self.assertEqual(scalona["cena"], 10.0)
        self.assertEqual(scalona["pobrano"], 5.0)
        self.assertTrue(scalona["nieudane"])

    def test_skladniki_budzetu_kraken_licza_tez_udane_pobranie(self):
        start = time.monotonic() - 0.4
        proba = stanowisko._ProbaPobrania("Kraken", 0.9, start, start + 0.9)
        proba.dns = 0.05
        proba.tcp = 0.04
        proba.tls = 0.11
        proba.przed_wyslaniem = 0.30
        proba.naglowki = 0.08
        proba.body = 0.02
        stanowisko._watek_deadline.proba = proba
        try:
            stanowisko._zapisz_probe({"cena": 3.0, "blad": "", "nieudane": False})
        finally:
            stanowisko._watek_deadline.proba = None
        kraken = next(
            item for item in stanowisko.widok_diagnostyki()["od_startu"]["zrodla"]
            if item["zrodlo"] == "Kraken"
        )
        self.assertEqual(kraken["proby"], 1)
        self.assertEqual(kraken["udane"], 1)
        self.assertEqual(kraken["bledy"], 0)
        sklad = kraken["skladniki"]
        self.assertAlmostEqual(sklad["dns_s"], 0.05, places=3)
        self.assertAlmostEqual(sklad["tcp_s"], 0.04, places=3)
        self.assertAlmostEqual(sklad["tls_s"], 0.11, places=3)
        self.assertAlmostEqual(sklad["przed_wyslaniem_s"], 0.30, places=3)
        self.assertAlmostEqual(sklad["naglowki_s"], 0.08, places=3)
        self.assertAlmostEqual(sklad["body_s"], 0.02, places=3)
        self.assertAlmostEqual(sklad["budzet_s"], 0.9, places=3)
        self.assertAlmostEqual(sklad["zostalo_na_odpowiedz_s"], 0.40, places=3)
        html = Path("app.py").read_text(encoding="utf-8")
        self.assertIn("zostało na odpowiedź", html)
        instrukcja = Path("README.md").read_text(encoding="utf-8")
        self.assertIn("KRAKEN_DEADLINE_S=1.2", instrukcja)
        self.assertIn("Testy jednostkowe nie są tym pomiarem", instrukcja)

    def _assert_odstep_odbioru(self, odbiory, minimum=0.98):
        self.assertGreaterEqual(len(odbiory), 1)
        for wczesniej, pozniej in zip(odbiory, odbiory[1:]):
            self.assertGreaterEqual(pozniej - wczesniej, minimum)

    def test_zamkniecie_polaczenia_kraken_czeka_na_nastepny_cykl(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odbiory = []
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, True, rodzaj="kraken", odbiory=odbiory
        )
        try:
            pierwszy = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            self.assertEqual(len(odbiory), 1)
            slot = stanowisko._utrzymane[("localhost", port)]
            slot.conn.sock.close()
            t0 = time.monotonic()
            drugi = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertLess(time.monotonic() - t0, 0.7)
            self.assertTrue(drugi["nieudane"])
            self.assertIsNone(drugi["cena"])
            self.assertIn("odłożone żądanie", drugi["blad"])
            self.assertIn("limit żądań Kraken", drugi["blad"])
            self.assertEqual(len(odbiory), 1)
            self.assertIsNotNone(slot.conn)
            self.assertTrue(stanowisko._polaczenie_otwarte(slot.conn))
            self.assertEqual(len(przyjecia), 2)
            time.sleep(1.05)
            trzeci = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertAlmostEqual(trzeci["cena"], 102)
            self.assertFalse(trzeci["nieudane"])
            self.assertEqual(len(odbiory), 2)
            self._assert_odstep_odbioru(odbiory)
            self.assertEqual(len(przyjecia), 2)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "ponowione")
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_ponowienie_kraken_nie_lamie_limitu_zadan(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odbiory = []
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert,
            klucz,
            0,
            False,
            rodzaj="kraken",
            odbiory=odbiory,
            bez_odpowiedzi_od=2,
        )
        try:
            pierwszy = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            self.assertEqual(len(odbiory), 1)
            time.sleep(1.05)
            t0 = time.monotonic()
            drugi = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertLess(time.monotonic() - t0, 0.7)
            self.assertTrue(drugi["nieudane"])
            self.assertIsNone(drugi["cena"])
            self.assertIn("odłożone żądanie", drugi["blad"])
            self.assertIn("limit żądań Kraken", drugi["blad"])
            self.assertEqual(len(odbiory), 2)
            self._assert_odstep_odbioru(odbiory)
            self.assertEqual(len(przyjecia), 2)
            slot = stanowisko._utrzymane[("localhost", port)]
            self.assertIsNotNone(slot.conn)
            self.assertTrue(stanowisko._polaczenie_otwarte(slot.conn))
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_oczekiwanie_na_zamek_kraken_respektuje_deadline(self):
        self.assertEqual(stanowisko.timeout_pobrania("Kraken"), stanowisko.TIMEOUT_POBRANIA_S)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odebrano = threading.Event()
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0.5, False, odebrano, rodzaj="kraken"
        )
        wynik_pierwszego = {}

        def pierwszy():
            t0 = time.monotonic()
            wynik_pierwszego["wynik"] = self._pobierz_kraken_lokalnie(port, 0.9)
            wynik_pierwszego["czas"] = time.monotonic() - t0

        watek = threading.Thread(target=pierwszy)
        try:
            watek.start()
            self.assertTrue(odebrano.wait(2))
            slot = stanowisko._utrzymane[("localhost", port)]
            zachowane = slot.conn
            self.assertIsNotNone(zachowane)
            self.assertTrue(slot.lock.locked())
            t1 = time.monotonic()
            drugi = self._pobierz_kraken_lokalnie(port, 0.15)
            czekanie = time.monotonic() - t1
            self.assertTrue(drugi["blad"].startswith("deadline:"))
            self.assertIn("oczekiwania na połączenie", drugi["blad"])
            self.assertIsNone(drugi["cena"])
            self.assertGreater(czekanie, 0.1)
            self.assertLess(czekanie, 0.35)
            self.assertIs(slot.conn, zachowane)
            self.assertTrue(slot.lock.locked())
            watek.join(3)
            self.assertFalse(watek.is_alive())
            self.assertAlmostEqual(wynik_pierwszego["wynik"]["cena"], 101)
            self.assertFalse(wynik_pierwszego["wynik"]["nieudane"])
            self.assertGreater(wynik_pierwszego["czas"], 0.4)
            self.assertLess(wynik_pierwszego["czas"], 0.85)
            self.assertFalse(slot.lock.locked())
            time.sleep(1.05)
            trzeci = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertAlmostEqual(trzeci["cena"], 102)
            self.assertFalse(trzeci["nieudane"])
            self.assertEqual(len(przyjecia), 1)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "ponowione")
            self.assertEqual(stanowisko._diagnostyka[-1]["zrodlo"], "Kraken")
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)
            watek.join(2)

    def test_dwa_natychmiastowe_odczyty_kraken_trzymaja_sekunde(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odbiory = []
        port, _przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="kraken", odbiory=odbiory
        )
        try:
            pierwszy = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            t0 = time.monotonic()
            drugi = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertLess(time.monotonic() - t0, 0.4)
            self.assertTrue(drugi["nieudane"])
            self.assertIsNone(drugi["cena"])
            self.assertIn("odłożone żądanie", drugi["blad"])
            self.assertIn("limit żądań Kraken", drugi["blad"])
            self.assertEqual(len(odbiory), 1)
            slot = stanowisko._utrzymane[("localhost", port)]
            self.assertTrue(stanowisko._polaczenie_otwarte(slot.conn))
            time.sleep(max(0.0, odbiory[0] + 1.05 - time.monotonic()))
            trzeci = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertAlmostEqual(trzeci["cena"], 102)
            self.assertFalse(trzeci["nieudane"])
            self.assertEqual(len(odbiory), 2)
            self._assert_odstep_odbioru(odbiory)
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_wolny_tls_kraken_nie_skraca_odstepu_zadan(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odbiory = []
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="kraken", odbiory=odbiory, opoznienie_tls=0.5
        )
        try:
            t0 = time.monotonic()
            pierwszy = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            self.assertGreater(odbiory[0] - t0, 0.4)
            wyslano = odbiory[0]
            start = max(t0 + 1.02, wyslano + 0.25)
            if wyslano + 1.0 - start > 0.7:
                start = wyslano + 0.3
            time.sleep(max(0.0, start - time.monotonic()))
            self.assertGreaterEqual(time.monotonic() - t0, 1.0)
            self.assertLess(time.monotonic() - wyslano, 0.85)
            drugi = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertAlmostEqual(drugi["cena"], 102)
            self.assertFalse(drugi["nieudane"])
            self.assertEqual(len(odbiory), 2)
            self._assert_odstep_odbioru(odbiory)
            self.assertEqual(len(przyjecia), 1)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "ponowione")
            self.assertEqual(stanowisko._diagnostyka[-1]["tls_s"], 0)
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_odlozone_zadanie_kraken_nie_odswieza_cache(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odbiory = []
        port, _przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="kraken", odbiory=odbiory
        )
        poprzedni, _stara = self._cache_kraken()

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            pierwszy = self._pobierz_kraken_lokalnie(port, 0.9)
            stanowisko._inflight.add("Kraken")
            stanowisko._po_pobraniu("Kraken", _Gotowe(pierwszy))
            cena = stanowisko._cache["Kraken"]["cena"]
            pobrano = stanowisko._cache["Kraken"]["pobrano"]
            self.assertAlmostEqual(cena, 101)
            self.assertIsNotNone(pobrano)
            drugi = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertIn("odłożone żądanie", drugi["blad"])
            self.assertEqual(len(odbiory), 1)
            stanowisko._inflight.add("Kraken")
            stanowisko._po_pobraniu("Kraken", _Gotowe(drugi))
            self.assertEqual(stanowisko._cache["Kraken"]["cena"], cena)
            self.assertEqual(stanowisko._cache["Kraken"]["pobrano"], pobrano)
            slot = stanowisko._utrzymane[("localhost", port)]
            self.assertTrue(stanowisko._polaczenie_otwarte(slot.conn))
        finally:
            self._przywroc_cache(poprzedni)
            self._wylacz_tls_testu(oryginal, zamknij)

    def _cache_kraken(self):
        poprzedni = {
            klucz: dict(wartosc) for klucz, wartosc in stanowisko._cache.items()
        }
        stara = 33.0
        stanowisko._cache["Kraken"] = {
            "zrodlo": "Kraken",
            "cena": 77.0,
            "blad": "",
            "nieudane": False,
            "pobrano": stara,
            "host": "localhost",
        }
        return poprzedni, stara

    def _przywroc_cache(self, poprzedni):
        stanowisko._cache.clear()
        stanowisko._cache.update(poprzedni)

    def test_spozniona_odpowiedz_kraken_nie_odswieza_cache(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0.7, False, rodzaj="kraken"
        )
        poprzedni, stara = self._cache_kraken()

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            t0 = time.monotonic()
            wynik = self._pobierz_kraken_lokalnie(port, 0.35)
            elapsed = time.monotonic() - t0
            self.assertTrue(wynik["blad"].startswith("deadline:"))
            self.assertIsNone(wynik["cena"])
            self.assertGreater(elapsed, 0.2)
            self.assertLess(elapsed, 0.7)
            stanowisko._inflight.add("Kraken")
            stanowisko._po_pobraniu("Kraken", _Gotowe(wynik))
            self.assertEqual(stanowisko._cache["Kraken"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Kraken"]["pobrano"], stara)
            self.assertTrue(stanowisko._cache["Kraken"]["nieudane"])
            slot = stanowisko._utrzymane.get(("localhost", port))
            self.assertIsNotNone(slot)
            self.assertIsNone(slot.conn)
            self.assertEqual(len(przyjecia), 1)
        finally:
            self._przywroc_cache(poprzedni)
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_blad_api_kraken_nie_odswieza_cache(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="kraken-blad"
        )
        poprzedni, stara = self._cache_kraken()

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            wynik = self._pobierz_kraken_lokalnie(port, 0.9)
            self.assertTrue(wynik["nieudane"])
            self.assertIsNone(wynik["cena"])
            self.assertIn("EService:Unavailable", wynik["blad"])
            stanowisko._inflight.add("Kraken")
            stanowisko._po_pobraniu("Kraken", _Gotowe(wynik))
            self.assertEqual(stanowisko._cache["Kraken"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Kraken"]["pobrano"], stara)
            self.assertTrue(stanowisko._cache["Kraken"]["nieudane"])
            slot = stanowisko._utrzymane.get(("localhost", port))
            self.assertIsNotNone(slot)
            self.assertIsNotNone(slot.conn)
            self.assertEqual(len(przyjecia), 1)
        finally:
            self._przywroc_cache(poprzedni)
            self._wylacz_tls_testu(oryginal, zamknij)

    def _pobierz_jupiter_lokalnie(self, port, timeout):
        return stanowisko._pobierz_zrodlo(
            "Jupiter",
            f"https://localhost:{port}/price/v3?ids={stanowisko.SOL_MINT}",
            "parsuj_jupiter",
            stanowisko.pobierz_z_naglowkami,
            timeout,
        )

    def test_dwa_odczyty_jupiter_tym_samym_polaczeniem(self):
        self.assertEqual(stanowisko.timeout_pobrania("Jupiter"), 0.9)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.ZAPAS_OKNA_S, 1.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        port, przyjecia, ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="jupiter"
        )
        try:
            stanowisko._diagnostyka.clear()
            pierwszy = self._pobierz_jupiter_lokalnie(port, 0.9)
            time.sleep(2.05)
            drugi = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            self.assertAlmostEqual(drugi["cena"], 102)
            self.assertFalse(drugi["nieudane"])
            self.assertEqual(len(przyjecia), 1)
            self.assertEqual(len(ceny), 2)
            proby = [item for item in stanowisko._diagnostyka if item["zrodlo"] == "Jupiter"]
            self.assertEqual([item["polaczenie"] for item in proby], ["nowe", "ponowione"])
            self.assertEqual(proby[0]["budzet_s"], 0.9)
            self.assertEqual(proby[1]["budzet_s"], 0.9)
            self.assertGreater(proby[0]["tls_s"], 0)
            self.assertEqual(proby[1]["dns_s"], 0)
            self.assertEqual(proby[1]["tcp_s"], 0)
            self.assertEqual(proby[1]["tls_s"], 0)
            self.assertEqual(len(stanowisko._utrzymane), 1)

            def otwieracz(url, timeout=1):
                return {"data": [{"last": "3"}]}

            okx = stanowisko._pobierz_zrodlo("OKX", stanowisko._OKX, "parsuj_okx", otwieracz, 0.9)
            self.assertAlmostEqual(okx["cena"], 3)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "")
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_budzik_jupiter_nie_zrywa_nastepnego_odczytu(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="jupiter"
        )
        try:
            stanowisko._diagnostyka.clear()
            t0 = time.monotonic()
            pierwszy = self._pobierz_jupiter_lokalnie(port, 0.4)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            time.sleep(2.05)
            self.assertGreater(time.monotonic() - t0, 2.0)
            drugi = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertAlmostEqual(drugi["cena"], 102)
            self.assertFalse(drugi["nieudane"])
            self.assertEqual(len(przyjecia), 1)
            self.assertEqual(
                [item["polaczenie"] for item in stanowisko._diagnostyka if item["zrodlo"] == "Jupiter"],
                ["nowe", "ponowione"],
            )
            self.assertEqual(stanowisko._diagnostyka[0]["budzet_s"], 0.4)
            self.assertEqual(stanowisko._diagnostyka[-1]["budzet_s"], 0.9)
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_zamkniecie_polaczenia_jupiter_nie_wysyla_drugiego_zadania(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odbiory = []
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, True, rodzaj="jupiter", odbiory=odbiory
        )
        try:
            pierwszy = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            self.assertEqual(len(odbiory), 1)
            self.assertEqual(len(przyjecia), 1)
            przed_odbiory = len(odbiory)
            przed_przyjecia = len(przyjecia)
            drugi = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertTrue(drugi["nieudane"])
            self.assertIsNone(drugi["cena"])
            self.assertIn("odłożone żądanie", drugi["blad"])
            self.assertIn("harmonogram Jupiter", drugi["blad"])
            self.assertEqual(len(odbiory), przed_odbiory)
            self.assertEqual(len(przyjecia), przed_przyjecia)
            slot = stanowisko._utrzymane.get(("localhost", port))
            self.assertIsNotNone(slot)
            self.assertTrue(stanowisko._polaczenie_otwarte(slot.conn))
            slot.conn.sock.close()
            time.sleep(2.05)
            trzeci = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertAlmostEqual(trzeci["cena"], 102)
            self.assertFalse(trzeci["nieudane"])
            self.assertEqual(len(odbiory), przed_odbiory + 1)
            self.assertEqual(len(przyjecia), przed_przyjecia + 1)
            self.assertGreaterEqual(odbiory[-1] - odbiory[0], 1.98)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "nowe")
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_oczekiwanie_na_zamek_jupiter_respektuje_deadline(self):
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odebrano = threading.Event()
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0.5, False, odebrano, rodzaj="jupiter"
        )
        wynik_pierwszego = {}

        def pierwszy():
            t0 = time.monotonic()
            wynik_pierwszego["wynik"] = self._pobierz_jupiter_lokalnie(port, 0.9)
            wynik_pierwszego["czas"] = time.monotonic() - t0

        watek = threading.Thread(target=pierwszy)
        try:
            watek.start()
            self.assertTrue(odebrano.wait(2))
            slot = stanowisko._utrzymane[("localhost", port)]
            zachowane = slot.conn
            self.assertIsNotNone(zachowane)
            self.assertTrue(slot.lock.locked())
            t1 = time.monotonic()
            drugi = self._pobierz_jupiter_lokalnie(port, 0.15)
            czekanie = time.monotonic() - t1
            self.assertTrue(drugi["blad"].startswith("deadline:"))
            self.assertIn("oczekiwania na połączenie", drugi["blad"])
            self.assertIsNone(drugi["cena"])
            self.assertGreater(czekanie, 0.1)
            self.assertLess(czekanie, 0.35)
            self.assertIs(slot.conn, zachowane)
            self.assertTrue(slot.lock.locked())
            watek.join(3)
            self.assertFalse(watek.is_alive())
            self.assertAlmostEqual(wynik_pierwszego["wynik"]["cena"], 101)
            self.assertFalse(wynik_pierwszego["wynik"]["nieudane"])
            self.assertGreater(wynik_pierwszego["czas"], 0.4)
            self.assertLess(wynik_pierwszego["czas"], 0.85)
            self.assertFalse(slot.lock.locked())
            time.sleep(max(0.0, 2.05 - wynik_pierwszego["czas"]))
            trzeci = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertAlmostEqual(trzeci["cena"], 102)
            self.assertFalse(trzeci["nieudane"])
            self.assertEqual(len(przyjecia), 1)
            self.assertEqual(stanowisko._diagnostyka[-1]["polaczenie"], "ponowione")
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)
            watek.join(2)

    def test_reset_okna_jupiter_z_utrzymanego_polaczenia(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert,
            klucz,
            0,
            False,
            rodzaj="jupiter",
            naglowki=lambda: {
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(time.time() + 3),
            },
        )
        poprzedni = {klucz_cache: dict(wartosc) for klucz_cache, wartosc in stanowisko._cache.items()}
        nastepne = dict(stanowisko._nastepne)

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            wynik = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertAlmostEqual(wynik["cena"], 101)
            self.assertEqual(wynik["pozostalo"], 0.0)
            self.assertGreater(wynik["reset_za"], 1)
            self.assertLess(wynik["reset_za"], 4)
            self.assertEqual(
                stanowisko.czekanie_po_odpowiedzi("Jupiter", wynik, 0),
                wynik["reset_za"] + stanowisko.ZAPAS_OKNA_S,
            )
            stanowisko._inflight.add("Jupiter")
            przed = time.monotonic()
            stanowisko._po_pobraniu("Jupiter", _Gotowe(wynik))
            self.assertAlmostEqual(stanowisko._cache["Jupiter"]["cena"], 101)
            zostalo = stanowisko._nastepne["Jupiter"] - przed
            self.assertGreater(zostalo, stanowisko.INTERWAL_JUPITER_S)
            self.assertLess(zostalo, 5)
            self.assertEqual(len(przyjecia), 1)
            self.assertIsNotNone(stanowisko._utrzymane[("localhost", port)].conn)
        finally:
            stanowisko._cache.clear()
            stanowisko._cache.update(poprzedni)
            stanowisko._nastepne.clear()
            stanowisko._nastepne.update(nastepne)
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_http_429_jupiter_nie_odswieza_cache_i_czeka(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert,
            klucz,
            0,
            False,
            rodzaj="jupiter",
            status=429,
            naglowki=lambda: {
                "Retry-After": "5",
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(time.time() + 3),
            },
        )
        poprzedni = {klucz_cache: dict(wartosc) for klucz_cache, wartosc in stanowisko._cache.items()}
        nastepne = dict(stanowisko._nastepne)
        seria = dict(stanowisko._serie_429)
        licznik = stanowisko._liczniki.get("jupiter_429", 0)
        stanowisko._cache["Jupiter"] = {
            "zrodlo": "Jupiter",
            "cena": 77.0,
            "blad": "",
            "nieudane": False,
            "pobrano": 33.0,
            "host": "localhost",
        }

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            wynik = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertEqual(wynik["blad"], "HTTP 429")
            self.assertIsNone(wynik["cena"])
            self.assertIsNone(wynik["pobrano"])
            self.assertEqual(wynik["retry_after"], 5.0)
            self.assertEqual(wynik["pozostalo"], 0.0)
            self.assertGreater(wynik["reset_za"], 1)
            self.assertEqual(stanowisko.czekanie_po_odpowiedzi("Jupiter", wynik, 1), 5.0)
            stanowisko._inflight.add("Jupiter")
            stanowisko._serie_429["Jupiter"] = 0
            przed = time.monotonic()
            stanowisko._po_pobraniu("Jupiter", _Gotowe(wynik))
            self.assertEqual(stanowisko._cache["Jupiter"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Jupiter"]["pobrano"], 33.0)
            self.assertTrue(stanowisko._cache["Jupiter"]["nieudane"])
            self.assertEqual(stanowisko._liczniki["jupiter_429"], licznik + 1)
            zostalo = stanowisko._nastepne["Jupiter"] - przed
            self.assertGreater(zostalo, 4.5)
            self.assertLess(zostalo, 5.5)
            self.assertEqual(len(przyjecia), 1)
            self.assertIsNotNone(stanowisko._utrzymane[("localhost", port)].conn)
        finally:
            stanowisko._cache.clear()
            stanowisko._cache.update(poprzedni)
            stanowisko._nastepne.clear()
            stanowisko._nastepne.update(nastepne)
            stanowisko._serie_429.clear()
            stanowisko._serie_429.update(seria)
            stanowisko._liczniki["jupiter_429"] = licznik
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_spozniona_odpowiedz_jupiter_nie_odswieza_cache(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0.7, False, rodzaj="jupiter"
        )
        poprzedni = {klucz_cache: dict(wartosc) for klucz_cache, wartosc in stanowisko._cache.items()}
        stanowisko._cache["Jupiter"] = {
            "zrodlo": "Jupiter",
            "cena": 77.0,
            "blad": "",
            "nieudane": False,
            "pobrano": 33.0,
            "host": "localhost",
        }

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            wynik = self._pobierz_jupiter_lokalnie(port, 0.35)
            self.assertTrue(wynik["blad"].startswith("deadline:"))
            self.assertIsNone(wynik["cena"])
            stanowisko._inflight.add("Jupiter")
            stanowisko._po_pobraniu("Jupiter", _Gotowe(wynik))
            self.assertEqual(stanowisko._cache["Jupiter"]["cena"], 77.0)
            self.assertEqual(stanowisko._cache["Jupiter"]["pobrano"], 33.0)
            slot = stanowisko._utrzymane.get(("localhost", port))
            self.assertIsNotNone(slot)
            self.assertIsNone(slot.conn)
            self.assertEqual(len(przyjecia), 1)
        finally:
            stanowisko._cache.clear()
            stanowisko._cache.update(poprzedni)
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_harmonogram_jupiter_liczy_odstep_od_wyslania_http(self):
        from concurrent.futures import ThreadPoolExecutor

        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odbiory = []
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="jupiter", odbiory=odbiory, opoznienie_tls=0.5
        )
        pool = ThreadPoolExecutor(max_workers=2)
        poprzedni_pool = stanowisko._pool
        specyfikacje = stanowisko.SPECYFIKACJE
        lokalny = f"https://localhost:{port}/price/v3?ids={stanowisko.SOL_MINT}"
        stanowisko.SPECYFIKACJE = tuple(
            (nazwa, lokalny if nazwa == "Jupiter" else url, parser)
            for nazwa, url, parser in specyfikacje
        )
        nastepne = dict(stanowisko._nastepne)
        inflight = set(stanowisko._inflight)
        liczniki = dict(stanowisko._liczniki)

        def czekaj(warunek, limit):
            koniec = time.monotonic() + limit
            while time.monotonic() < koniec:
                if warunek():
                    return True
                time.sleep(0.01)
            return warunek()

        try:
            stanowisko._pool = pool
            teraz = time.monotonic()
            for nazwa, _url, _parser in stanowisko.SPECYFIKACJE:
                stanowisko._nastepne[nazwa] = teraz + 1000
            stanowisko._nastepne["Jupiter"] = 0
            stanowisko._inflight.clear()
            stanowisko._start_due(stanowisko.pobierz_z_naglowkami)
            self.assertTrue(czekaj(lambda: len(odbiory) >= 1 and "Jupiter" not in stanowisko._inflight, 3))
            start = stanowisko._nastepne["Jupiter"] - stanowisko.INTERWAL_JUPITER_S
            self.assertGreater(odbiory[0] - start, 0.45)
            cel = start + 2.020
            time.sleep(max(0.0, cel - time.monotonic()))
            self.assertGreaterEqual(time.monotonic() - start, 2.020)
            self.assertLess(time.monotonic() - odbiory[0], 1.70)
            stanowisko._start_due(stanowisko.pobierz_z_naglowkami)
            self.assertTrue(czekaj(lambda: len(odbiory) >= 2 and "Jupiter" not in stanowisko._inflight, 3))
            self.assertGreaterEqual(odbiory[1] - odbiory[0], 1.98)
            self.assertEqual(len(przyjecia), 1)
            proby = [item for item in stanowisko._diagnostyka if item["zrodlo"] == "Jupiter"]
            self.assertEqual([item["polaczenie"] for item in proby], ["nowe", "ponowione"])
            self.assertTrue(proby[0]["udane"])
            self.assertTrue(proby[1]["udane"])
            self.assertEqual(proby[1]["tls_s"], 0)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            stanowisko._pool = poprzedni_pool
            stanowisko.SPECYFIKACJE = specyfikacje
            stanowisko._nastepne.clear()
            stanowisko._nastepne.update(nastepne)
            stanowisko._inflight.clear()
            stanowisko._inflight.update(inflight)
            stanowisko._liczniki.clear()
            stanowisko._liczniki.update(liczniki)
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_odlozony_jupiter_zostawia_cene_i_gniazdo(self):
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odbiory = []
        port, _przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="jupiter", odbiory=odbiory
        )
        poprzedni = {klucz_cache: dict(wartosc) for klucz_cache, wartosc in stanowisko._cache.items()}

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            pierwszy = self._pobierz_jupiter_lokalnie(port, 0.9)
            stanowisko._inflight.add("Jupiter")
            stanowisko._po_pobraniu("Jupiter", _Gotowe(pierwszy))
            cena = stanowisko._cache["Jupiter"]["cena"]
            pobrano = stanowisko._cache["Jupiter"]["pobrano"]
            self.assertAlmostEqual(cena, 101)
            t0 = time.monotonic()
            drugi = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertLess(time.monotonic() - t0, 0.4)
            self.assertIn("odłożone żądanie", drugi["blad"])
            self.assertIn("harmonogram Jupiter", drugi["blad"])
            self.assertIsNone(drugi["cena"])
            self.assertEqual(len(odbiory), 1)
            stanowisko._inflight.add("Jupiter")
            stanowisko._po_pobraniu("Jupiter", _Gotowe(drugi))
            self.assertEqual(stanowisko._cache["Jupiter"]["cena"], cena)
            self.assertEqual(stanowisko._cache["Jupiter"]["pobrano"], pobrano)
            slot = stanowisko._utrzymane[("localhost", port)]
            self.assertTrue(stanowisko._polaczenie_otwarte(slot.conn))
        finally:
            stanowisko._cache.clear()
            stanowisko._cache.update(poprzedni)
            self._wylacz_tls_testu(oryginal, zamknij)

    def _marker_cg(self) -> str:
        # Znacznik testowy, nie klucz API.
        return "marker-" + "test-cg"

    def test_parser_coingecko_onchain_i_odniesienie(self):
        onchain = {
            "data": {
                "id": "solana",
                "type": "simple_token_price",
                "attributes": {
                    "token_prices": {SOL_MINT: "142.5"},
                    "h24_price_change_percentage": {SOL_MINT: "1.25"},
                    "last_trade_timestamp": {SOL_MINT: "1700000000"},
                },
            }
        }
        sparsowane = stanowisko.parsuj_coingecko_onchain(onchain)
        self.assertAlmostEqual(sparsowane["cena"], 142.5)
        self.assertAlmostEqual(sparsowane["zmiana_24h"], 1.25)
        self.assertEqual(sparsowane["ostatni_handel"], 1700000000)
        proste = stanowisko.parsuj_coingecko_simple(
            {"solana": {"usd": 141.2, "last_updated_at": 1700000001}}
        )
        self.assertAlmostEqual(proste["cena"], 141.2)
        self.assertEqual(proste["last_updated_at"], 1700000001)
        with self.assertRaises(ValueError):
            stanowisko.parsuj_coingecko_onchain({"data": {"attributes": {}}})
        with self.assertRaises(ValueError):
            stanowisko.parsuj_coingecko_simple({"bitcoin": {"usd": 1}})

    def test_coingecko_nie_nadpisuje_cache_gdy_odpowiedz_jest_spozniona_albo_stara(self):
        poprzednia = {
            "zrodlo": "CoinGecko",
            "cena": 80.0,
            "pobrano": 10.0,
            "ostatni_handel": 1_700_000_000,
            "czas_utc": "2026-12-01T00:00:00+00:00",
            "blad": "",
            "nieudane": False,
            "odniesienie_usd": 79.0,
            "odniesienie_at": 1_700_000_000,
        }
        stanowisko._cache["CoinGecko"] = dict(poprzednia)
        os.environ["COINGECKO_API_KEY"] = self._marker_cg()

        def spi(url, timeout=1, naglowki=None):
            time.sleep(float(timeout) + 0.05)
            return {
                "data": {
                    "attributes": {
                        "token_prices": {SOL_MINT: "999"},
                        "last_trade_timestamp": {SOL_MINT: "1700000999"},
                    }
                }
            }

        pozno = stanowisko.pobierz_coingecko_raz(otwieracz=spi, timeout=0.15)
        self.assertEqual(pozno["cena"], 80.0)
        self.assertEqual(pozno["pobrano"], 10.0)
        self.assertEqual(pozno["ostatni_handel"], 1_700_000_000)

        def starsza(url, timeout=1, naglowki=None):
            if "simple/price" in url:
                return {"solana": {"usd": 1, "last_updated_at": 1}}
            return {
                "data": {
                    "attributes": {
                        "token_prices": {SOL_MINT: "50"},
                        "last_trade_timestamp": {SOL_MINT: "1600000000"},
                    }
                }
            }

        stara = stanowisko.pobierz_coingecko_raz(otwieracz=starsza, timeout=1.0)
        self.assertEqual(stara["cena"], 80.0)
        self.assertEqual(stara["pobrano"], 10.0)
        self.assertEqual(stara["ostatni_handel"], 1_700_000_000)
        self.assertEqual(stara["odniesienie_usd"], 79.0)

        def awaria(url, timeout=1, naglowki=None):
            raise URLError("awaria sieci")

        blad = stanowisko.pobierz_coingecko_raz(otwieracz=awaria, timeout=0.5)
        self.assertEqual(blad["cena"], 80.0)
        self.assertEqual(blad["pobrano"], 10.0)
        self.assertIn("awaria sieci", blad["blad"])
        self.assertTrue(blad["nieudane"])

        wyprzedzone = stanowisko.scal_coingecko(
            poprzednia,
            {
                "cena": 90.0,
                "pobrano": 30.0,
                "ostatni_handel": 1_700_000_000,
                "start": 5.0,
                "blad": "",
                "nieudane": False,
            },
        )
        self.assertEqual(wyprzedzone["cena"], 80.0)
        self.assertEqual(wyprzedzone["pobrano"], 10.0)
        nowsza_cena = stanowisko.scal_coingecko(
            {
                **poprzednia,
                "odniesienie_usd": 79.0,
                "odniesienie_at": 1_700_000_050,
            },
            {
                "cena": 88.0,
                "pobrano": 40.0,
                "ostatni_handel": 1_700_000_100,
                "blad": "",
                "nieudane": False,
                "odniesienie_odswiezone": True,
                "odniesienie_usd": 10.0,
                "odniesienie_at": 1_700_000_000,
                "tryb": "analyst",
            },
        )
        self.assertAlmostEqual(nowsza_cena["cena"], 88.0)
        self.assertEqual(nowsza_cena["pobrano"], 40.0)
        self.assertEqual(nowsza_cena["odniesienie_usd"], 79.0)
        self.assertEqual(nowsza_cena["odniesienie_at"], 1_700_000_050)

    def test_coingecko_bez_klucza_jest_niedostepne(self):
        os.environ.pop("COINGECKO_API_KEY", None)
        os.environ["COINGECKO_DEMO"] = "1"
        wywolania = []

        def otwieracz(url, timeout=1, naglowki=None):
            wywolania.append(url)
            raise AssertionError(url)

        wynik = stanowisko.pobierz_coingecko_raz(otwieracz=otwieracz, timeout=0.2)
        self.assertEqual(wywolania, [])
        self.assertFalse(wynik["dostepne"])
        self.assertEqual(wynik["tryb"], "demo")
        self.assertEqual(wynik["blad"], "niedostępne")
        self.assertIsNone(wynik["cena"])
        self.assertIsNone(wynik["pobrano"])
        radar = stanowisko.ocen_radar({}, teraz=time.monotonic())
        self.assertFalse(radar["swieze"])
        wiersz = next(item for item in radar["zrodla"] if item["zrodlo"] == "CoinGecko")
        self.assertEqual(wiersz["blad"], "niedostępne")
        self.assertNotIn("CoinGecko", radar["powod_wstrzymania"])

    def test_klucz_coingecko_nie_wchodzi_do_url_ani_logu(self):
        marker = self._marker_cg()
        os.environ["COINGECKO_API_KEY"] = marker
        os.environ.pop("COINGECKO_DEMO", None)
        url_pro = stanowisko.url_coingecko_onchain()
        url_ref = stanowisko.url_coingecko_simple()
        self.assertTrue(url_pro.startswith(
            "https://pro-api.coingecko.com/api/v3/onchain/simple/networks/solana/token_price/"
            + SOL_MINT
        ))
        self.assertIn("include_24hr_price_change=true", url_pro)
        self.assertIn("include_last_updated_at=true", url_ref)
        self.assertNotIn(marker, url_pro)
        self.assertNotIn(marker, url_ref)
        self.assertNotIn("x_cg_", url_pro)
        self.assertNotIn("api_key", url_pro.lower())
        zadanie = stanowisko._zadanie(url_pro, None, {stanowisko.COINGECKO_NAGLOWEK_PRO: marker})
        self.assertNotIn(marker, zadanie.full_url)
        self.assertNotIn(marker, str(zadanie.headers))
        self.assertIn(marker, zadanie.unredirected_hdrs.values())
        widziane = []

        def otwieracz(url, timeout=1, naglowki=None):
            widziane.append((url, dict(naglowki or {})))
            raise URLError(marker + " " + url)

        with self.assertLogs("maly.coingecko", level="INFO") as dziennik:
            wynik = stanowisko.pobierz_coingecko_raz(otwieracz=otwieracz, timeout=0.4)
        self.assertTrue(widziane)
        self.assertTrue(widziane[0][0].startswith("https://pro-api.coingecko.com/"))
        self.assertNotIn(marker, widziane[0][0])
        self.assertEqual(widziane[0][1].get(stanowisko.COINGECKO_NAGLOWEK_PRO), marker)
        self.assertNotIn(stanowisko.COINGECKO_NAGLOWEK_DEMO, widziane[0][1])
        zlozone = "\n".join(dziennik.output)
        self.assertNotIn(marker, zlozone)
        self.assertNotIn(marker, wynik["blad"])
        self.assertNotIn(marker, json.dumps(stanowisko._cache["CoinGecko"]))
        stanowisko._cykl_cen()
        self.assertNotIn(marker, json.dumps(stanowisko.snapshot()))

        os.environ["COINGECKO_DEMO"] = "1"
        widziane.clear()

        def demo(url, timeout=1, naglowki=None):
            widziane.append((url, dict(naglowki or {})))
            if "simple/price" in url:
                return {"solana": {"usd": 101.5, "last_updated_at": 1_700_000_100}}
            return {
                "data": {
                    "attributes": {
                        "token_prices": {SOL_MINT: "101.25"},
                        "h24_price_change_percentage": {SOL_MINT: "0.4"},
                        "last_trade_timestamp": {SOL_MINT: "1700000100"},
                    }
                }
            }

        demo_wynik = stanowisko.pobierz_coingecko_raz(otwieracz=demo, timeout=1.0)
        self.assertAlmostEqual(demo_wynik["cena"], 101.25)
        self.assertTrue(widziane[0][0].startswith("https://api.coingecko.com/api/v3/"))
        self.assertNotIn(marker, widziane[0][0])
        self.assertEqual(widziane[0][1].get(stanowisko.COINGECKO_NAGLOWEK_DEMO), marker)
        self.assertNotIn(stanowisko.COINGECKO_NAGLOWEK_PRO, widziane[0][1])
        self.assertNotIn(marker, json.dumps(demo_wynik))

    def test_coingecko_w_medianie_i_poza_petla_400ms(self):
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_POBRANIA_S, 1.0)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.TIMEOUT_BINANCE_S, 2.2)
        self.assertEqual(stanowisko.TIMEOUT_OKX_S, 2.2)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertGreaterEqual(stanowisko.INTERWAL_COINGECKO_S, 1.0)
        self.assertLessEqual(stanowisko.INTERWAL_COINGECKO_S, 2.0)
        self.assertEqual(stanowisko.TIMEOUT_COINGECKO_S, stanowisko.timeout_pobrania("CoinGecko"))
        self.assertNotIn("CoinGecko", [item[0] for item in stanowisko.SPECYFIKACJE])
        self.assertNotIn("CoinGecko", stanowisko.zrodla_do_pobrania(0.0, {}, set()))
        przed_pobrania = stanowisko._liczniki["pobrania"]
        przed_cg = stanowisko._liczniki["coingecko_zapytania"]
        stanowisko._cykl_cen()
        self.assertEqual(stanowisko._liczniki["pobrania"], przed_pobrania)
        self.assertEqual(stanowisko._liczniki["coingecko_zapytania"], przed_cg)
        ceny = {
            "Jupiter": _swieze(100.0, "lite-api.jup.ag"),
            "Binance": _swieze(101.0, "binance"),
            "OKX": _swieze(102.0, "okx"),
            "Kraken": _swieze(103.0, "kraken"),
            "CoinGecko": _swieze(110.0, "pro-api.coingecko.com"),
        }
        radar = stanowisko.ocen_radar(ceny, teraz=time.monotonic())
        self.assertTrue(radar["swieze"])
        self.assertAlmostEqual(radar["mediana_cex"], 102.5)
        self.assertAlmostEqual(radar["luka"], (100.0 - radar["mediana_cex"]) / radar["mediana_cex"])
        coingecko = next(item for item in radar["zrodla"] if item["zrodlo"] == "CoinGecko")
        self.assertEqual(coingecko["atrybucja"], "Data by Coingecko API")
        self.assertAlmostEqual(coingecko["luka"], (100.0 - 110.0) / 110.0)
        for item in radar["zrodla"]:
            if item["zrodlo"] != "CoinGecko":
                self.assertNotIn("atrybucja", item)
        self.assertEqual(radar["coingecko"]["atrybucja"], "Data by Coingecko API")
        bez = _radar(100.0, (101.0, 102.0, 103.0))
        self.assertAlmostEqual(bez["mediana_cex"], 102.0)

    def test_atrybucja_coingecko_w_html_a_dry_run_zostaje(self):
        app_tekst = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        kod = Path(stanowisko.__file__).read_text(encoding="utf-8")
        self.assertIn("Data by Coingecko API", app_tekst)
        self.assertIn('item.zrodlo==="CoinGecko"', app_tekst)
        self.assertNotIn("<th>Data by Coingecko API</th>", app_tekst)
        self.assertIn("DRY_RUN", app_tekst)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        self.assertIn('WYSLANO_ON_CHAIN = "nie"', kod)
        self.assertNotIn("send_transaction", kod + app_tekst)
        self.assertNotIn("sign_transaction", kod + app_tekst)
        self.assertNotIn("Keypair", kod + app_tekst)
        self.assertNotIn(self._marker_cg(), kod + app_tekst)

    def _odpowiedz_czterech(self, url, timeout=1):
        if "jup.ag" in url:
            return {SOL_MINT: {"usdPrice": 100}}
        if "binance" in url:
            return {"price": "101"}
        if "okx.com" in url:
            return {"data": [{"last": "102"}]}
        if "kraken.com" in url:
            return {"error": [], "result": {"SOLUSD": {"c": ["103", "1"]}}}
        raise AssertionError(url)

    def test_harmonogram_demo_liczy_zadania_i_prognoze_31_dni(self):
        os.environ["COINGECKO_DEMO"] = "1"
        self.assertEqual(stanowisko.interwal_coingecko(), 600.0)
        self.assertEqual(stanowisko.interwal_pobrania("CoinGecko"), 600.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_COINGECKO_S, 1.5)
        self.assertNotIn("CoinGecko", [item[0] for item in stanowisko.SPECYFIKACJE])
        self.assertNotIn("CoinGecko", stanowisko.zrodla_do_pobrania(0.0, {}, set()))
        plan = stanowisko.prognoza_coingecko()
        self.assertEqual(plan["zadania_http"], 2)
        self.assertEqual(plan["ponowienia"], 0)
        self.assertEqual(plan["na_cykl"], 2)
        self.assertEqual(plan["interwal_s"], 600.0)
        self.assertEqual(plan["dni"], 31)
        self.assertEqual(plan["cykle"], 4464)
        self.assertEqual(plan["zuzycie"], 8928)
        z_ponowieniem = stanowisko.prognoza_coingecko(3, 1, 600)
        self.assertEqual(z_ponowieniem["ponowienia"], 1)
        self.assertEqual(z_ponowieniem["na_cykl"], 3)
        self.assertEqual(z_ponowieniem["zuzycie"], 13392)
        self.assertEqual(stanowisko.odstep_coingecko(0, 5), 600.0)
        self.assertEqual(stanowisko.odstep_coingecko(0, 900), 900.0)
        self.assertEqual(stanowisko.odstep_coingecko(10, 0), 590.0)

        os.environ.pop("COINGECKO_DEMO", None)
        self.assertEqual(stanowisko.interwal_coingecko(), 1.5)
        os.environ["COINGECKO_DEMO"] = "1"
        os.environ["COINGECKO_API_KEY"] = self._marker_cg()
        widziane = []

        def otwieracz(url, timeout=1, naglowki=None):
            widziane.append(url)
            if "simple/price" in url:
                return {"solana": {"usd": 72.64, "last_updated_at": 1796240684}}
            return {
                "data": {
                    "attributes": {
                        "token_prices": {SOL_MINT: "72.10"},
                        "h24_price_change_percentage": {SOL_MINT: "-1.2"},
                        "last_trade_timestamp": {SOL_MINT: "1796240000"},
                    }
                }
            }

        wynik = stanowisko.pobierz_coingecko_raz(otwieracz=otwieracz, timeout=1.0)
        self.assertEqual(len(widziane), 2)
        self.assertEqual(wynik["zadania_http"], 2)
        self.assertEqual(wynik["ponowienia"], 0)
        self.assertEqual(wynik["tryb"], "demo")
        self.assertTrue(wynik["czas_pobrania_utc"])
        self.assertEqual(wynik["czas_aktualizacji_utc"], "2026-12-02T19:44:44+00:00")
        self.assertNotEqual(wynik["czas_pobrania_utc"], wynik["czas_aktualizacji_utc"])
        self.assertAlmostEqual(wynik["odniesienie_usd"], 72.64)

        def bez_znacznika(url, timeout=1, naglowki=None):
            if "simple/price" in url:
                return {"solana": {"usd": 72.64}}
            return {
                "data": {
                    "attributes": {
                        "token_prices": {SOL_MINT: "72.20"},
                    }
                }
            }

        stanowisko._cache.pop("CoinGecko", None)
        bez = stanowisko.pobierz_coingecko_raz(otwieracz=bez_znacznika, timeout=1.0)
        self.assertTrue(bez["czas_pobrania_utc"])
        self.assertIsNone(bez["czas_aktualizacji_utc"])

        licznik = stanowisko._LicznikHTTP()
        licznik.odnotuj("https://api.coingecko.com/api/v3/simple/price")
        licznik.odnotuj("https://api.coingecko.com/api/v3/simple/price")
        self.assertEqual(licznik.zadania, 2)
        self.assertEqual(licznik.ponowienia, 1)

        naglowek = Message()
        naglowek["Retry-After"] = "5"

        def limit(url, timeout=1, naglowki=None):
            raise HTTPError(url, 429, "Too Many Requests", naglowek, None)

        odmowa = stanowisko.pobierz_coingecko_raz(otwieracz=limit, timeout=0.4)
        self.assertEqual(odmowa["zadania_http"], 1)
        self.assertEqual(odmowa["ponowienia"], 0)
        self.assertEqual(odmowa["retry_after"], 5.0)
        self.assertTrue(str(odmowa.get("blad") or "").startswith("HTTP 429"))
        self.assertIn("DRY_RUN", Path(__file__).with_name("app.py").read_text(encoding="utf-8"))

    def test_wolne_i_niedostepne_coingecko_nie_blokuje_zrodel(self):
        os.environ["COINGECKO_DEMO"] = "1"
        os.environ["COINGECKO_API_KEY"] = self._marker_cg()
        bramka = threading.Event()

        def wolne(url, timeout=1, naglowki=None):
            bramka.wait(2.0)
            raise URLError("wolne coin gecko")

        watek = threading.Thread(
            target=stanowisko.pobierz_coingecko_raz,
            kwargs={"otwieracz": wolne, "timeout": 1.5},
        )
        watek.start()
        try:
            t0 = time.monotonic()
            ceny = stanowisko.pobierz_ceny_raz(otwieracz=self._odpowiedz_czterech, timeout=0.8)
            self.assertLess(time.monotonic() - t0, 0.4)
        finally:
            bramka.set()
            watek.join(timeout=3)
        self.assertFalse(watek.is_alive())
        self.assertEqual(set(ceny), {"Jupiter", "Binance", "OKX", "Kraken"})
        for nazwa, oczekiwana in (
            ("Jupiter", 100.0),
            ("Binance", 101.0),
            ("OKX", 102.0),
            ("Kraken", 103.0),
        ):
            self.assertAlmostEqual(ceny[nazwa]["cena"], oczekiwana)
            self.assertFalse(ceny[nazwa]["nieudane"])
        radar = stanowisko.ocen_radar(ceny, teraz=time.monotonic())
        self.assertTrue(radar["swieze"])
        self.assertAlmostEqual(radar["mediana_cex"], 102.0)
        self.assertEqual(radar["coingecko"]["tryb"], "demo")
        self.assertTrue(radar["coingecko"]["referencyjna"])
        self.assertEqual(radar["coingecko"]["prognoza_31d"], 8928)
        self.assertNotIn("CoinGecko", radar["powod_wstrzymania"])

        os.environ.pop("COINGECKO_API_KEY", None)

        def niedostepne(url, timeout=1, naglowki=None):
            raise AssertionError(url)

        t1 = time.monotonic()
        puste = stanowisko.pobierz_coingecko_raz(otwieracz=niedostepne, timeout=0.2)
        ceny = stanowisko.pobierz_ceny_raz(otwieracz=self._odpowiedz_czterech, timeout=0.8)
        self.assertLess(time.monotonic() - t1, 0.4)
        self.assertEqual(puste["blad"], "niedostępne")
        self.assertEqual(puste["zadania_http"], 0)
        self.assertIsNone(puste["cena"])
        ceny["CoinGecko"] = {
            **puste,
            "cena": 110.0,
            "pobrano": time.monotonic(),
            "blad": "",
            "nieudane": False,
            "tryb": "demo",
        }
        z_referencja = stanowisko.ocen_radar(ceny, teraz=time.monotonic())
        self.assertTrue(z_referencja["swieze"])
        self.assertAlmostEqual(z_referencja["mediana_cex"], 102.0)
        wiersz = next(item for item in z_referencja["zrodla"] if item["zrodlo"] == "CoinGecko")
        self.assertTrue(wiersz["referencyjna"])
        self.assertNotIn("CoinGecko", z_referencja["powod_wstrzymania"])
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)

    def test_znaczniki_onchain_i_simple_price_sa_rozdzielone(self):
        os.environ["COINGECKO_DEMO"] = "1"
        os.environ["COINGECKO_API_KEY"] = self._marker_cg()
        self.assertEqual(stanowisko.interwal_coingecko(), 600.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        app_tekst = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn("DRY_RUN", app_tekst)
        self.assertIn("Czas ostatniego handlu", app_tekst)

        def otwieracz(url, timeout=1, naglowki=None):
            if "simple/price" in url:
                return {"solana": {"usd": 72.64, "last_updated_at": 1796240684}}
            return {
                "data": {
                    "attributes": {
                        "token_prices": {SOL_MINT: "72.10"},
                        "last_trade_timestamp": {SOL_MINT: "1796240000"},
                    }
                }
            }

        wynik = stanowisko.pobierz_coingecko_raz(otwieracz=otwieracz, timeout=1.0)
        self.assertEqual(wynik["odniesienie_at"], 1796240684)
        self.assertEqual(wynik["czas_aktualizacji_at"], 1796240684)
        self.assertEqual(wynik["czas_aktualizacji_utc"], "2026-12-02T19:44:44+00:00")
        self.assertEqual(wynik["ostatni_handel"], 1796240000)
        self.assertEqual(wynik["czas_ostatniego_handlu_utc"], "2026-12-02T19:33:20+00:00")
        self.assertNotEqual(wynik["czas_aktualizacji_utc"], wynik["czas_ostatniego_handlu_utc"])

        def tylko_handel(url, timeout=1, naglowki=None):
            if "simple/price" in url:
                return {"solana": {"usd": 70.0}}
            return {
                "data": {
                    "attributes": {
                        "token_prices": {SOL_MINT: "70.5"},
                        "last_trade_timestamp": {SOL_MINT: "1796241000"},
                    }
                }
            }

        stanowisko._cache.pop("CoinGecko", None)
        sam_handel = stanowisko.pobierz_coingecko_raz(otwieracz=tylko_handel, timeout=1.0)
        self.assertEqual(sam_handel["ostatni_handel"], 1796241000)
        self.assertEqual(sam_handel["czas_ostatniego_handlu_utc"], "2026-12-02T19:50:00+00:00")
        self.assertIsNone(sam_handel["odniesienie_at"])
        self.assertIsNone(sam_handel["czas_aktualizacji_utc"])
        self.assertNotEqual(
            sam_handel["czas_ostatniego_handlu_utc"],
            sam_handel["czas_aktualizacji_utc"],
        )
        ceny = {
            "Jupiter": _swieze(100.0, "lite-api.jup.ag"),
            "Binance": _swieze(101.0, "binance"),
            "OKX": _swieze(102.0, "okx"),
            "Kraken": _swieze(103.0, "kraken"),
            "CoinGecko": {
                **sam_handel,
                "pobrano": time.monotonic(),
                "blad": "",
                "nieudane": False,
                "tryb": "demo",
            },
        }
        radar = stanowisko.ocen_radar(ceny, teraz=time.monotonic())
        self.assertTrue(radar["swieze"])
        self.assertAlmostEqual(radar["mediana_cex"], 102.0)
        self.assertIsNone(radar["coingecko"]["czas_aktualizacji_utc"])
        self.assertEqual(
            radar["coingecko"]["czas_ostatniego_handlu_utc"],
            "2026-12-02T19:50:00+00:00",
        )

    def test_retry_after_900_liczy_sie_od_odpowiedzi(self):
        os.environ["COINGECKO_DEMO"] = "1"
        os.environ["COINGECKO_API_KEY"] = self._marker_cg()
        naglowek = Message()
        naglowek["Retry-After"] = "900"

        def wolne(url, timeout=1, naglowki=None):
            time.sleep(1.2)
            raise HTTPError(url, 429, "Too Many Requests", naglowek, None)

        t0 = time.monotonic()
        wynik = stanowisko.pobierz_coingecko_raz(otwieracz=wolne, timeout=2.0)
        minelo = time.monotonic() - t0
        self.assertGreaterEqual(minelo, 1.2)
        self.assertLess(minelo, 2.0)
        self.assertEqual(wynik["retry_after"], 900.0)
        self.assertTrue(str(wynik.get("blad") or "").startswith("HTTP 429"))
        czekanie = stanowisko.odstep_coingecko(minelo, wynik["retry_after"])
        self.assertEqual(czekanie, 900.0)
        self.assertGreater(czekanie, 900.0 - minelo)
        self.assertEqual(stanowisko.interwal_coingecko(), 600.0)

    def test_http_429_w_drugim_zadaniu_simple_price(self):
        os.environ["COINGECKO_DEMO"] = "1"
        os.environ["COINGECKO_API_KEY"] = self._marker_cg()
        naglowek = Message()
        naglowek["Retry-After"] = "900"
        widziane = []

        def otwieracz(url, timeout=1, naglowki=None):
            widziane.append(url)
            if "simple/price" in url:
                raise HTTPError(url, 429, "Too Many Requests", naglowek, None)
            return {
                "data": {
                    "attributes": {
                        "token_prices": {SOL_MINT: "71.0"},
                        "last_trade_timestamp": {SOL_MINT: "1796240000"},
                    }
                }
            }

        wynik = stanowisko.pobierz_coingecko_raz(otwieracz=otwieracz, timeout=1.0)
        self.assertEqual(len(widziane), 2)
        self.assertIn("simple/price", widziane[1])
        self.assertEqual(wynik["zadania_http"], 2)
        self.assertEqual(wynik["blad_odniesienia"], "HTTP 429")
        self.assertEqual(wynik["retry_after"], 900.0)
        self.assertAlmostEqual(wynik["cena"], 71.0)
        self.assertFalse(wynik["nieudane"])
        self.assertNotEqual(wynik.get("blad"), "HTTP 429")
        self.assertEqual(wynik["ostatni_handel"], 1796240000)
        self.assertEqual(wynik["czas_ostatniego_handlu_utc"], "2026-12-02T19:33:20+00:00")
        self.assertIsNone(wynik["czas_aktualizacji_utc"])
        self.assertIsNone(wynik.get("odniesienie_usd"))
        self.assertEqual(stanowisko.odstep_coingecko(1.2, wynik["retry_after"]), 900.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.interwal_coingecko(), 600.0)
        self.assertIn("DRY_RUN", Path(__file__).with_name("app.py").read_text(encoding="utf-8"))

    def test_profil_pro_600s_cena_referencyjna(self):
        os.environ["COINGECKO_DEMO"] = "0"
        os.environ["COINGECKO_INTERWAL_S"] = "600"
        os.environ["COINGECKO_REFERENCYJNA"] = "1"
        marker = self._marker_cg()
        os.environ["COINGECKO_API_KEY"] = marker
        self.assertEqual(stanowisko.baza_coingecko(), stanowisko.COINGECKO_PRO_BASE)
        self.assertEqual(stanowisko.naglowek_coingecko(), stanowisko.COINGECKO_NAGLOWEK_PRO)
        self.assertNotEqual(stanowisko.baza_coingecko(), stanowisko.COINGECKO_DEMO_BASE)
        self.assertEqual(stanowisko.tryb_coingecko(), "analyst")
        self.assertEqual(stanowisko.interwal_coingecko(), 600.0)
        self.assertEqual(stanowisko.interwal_pobrania("CoinGecko"), 600.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.odstep_coingecko(1.2, 900), 900.0)
        plan = stanowisko.prognoza_coingecko()
        self.assertEqual(plan["zadania_http"], 2)
        self.assertEqual(plan["interwal_s"], 600.0)
        self.assertEqual(plan["zuzycie"], 8928)
        widziane = []

        def otwieracz(url, timeout=1, naglowki=None):
            widziane.append((url, dict(naglowki or {})))
            if "simple/price" in url:
                return {"solana": {"usd": 72.64, "last_updated_at": 1796240684}}
            return {
                "data": {
                    "attributes": {
                        "token_prices": {SOL_MINT: "71.0"},
                        "last_trade_timestamp": {SOL_MINT: "1796240000"},
                    }
                }
            }

        wynik = stanowisko.pobierz_coingecko_raz(otwieracz=otwieracz, timeout=1.0)
        self.assertEqual(len(widziane), 2)
        self.assertTrue(widziane[0][0].startswith("https://pro-api.coingecko.com/api/v3/"))
        self.assertTrue(widziane[1][0].startswith("https://pro-api.coingecko.com/api/v3/simple/price"))
        self.assertEqual(widziane[0][1].get(stanowisko.COINGECKO_NAGLOWEK_PRO), marker)
        self.assertNotIn(stanowisko.COINGECKO_NAGLOWEK_DEMO, widziane[0][1])
        self.assertNotIn(marker, widziane[0][0])
        self.assertNotIn(marker, widziane[1][0])
        self.assertAlmostEqual(wynik["cena"], 71.0)
        self.assertEqual(wynik["tryb"], "analyst")
        self.assertEqual(wynik["czas_aktualizacji_utc"], "2026-12-02T19:44:44+00:00")
        self.assertEqual(wynik["czas_ostatniego_handlu_utc"], "2026-12-02T19:33:20+00:00")
        self.assertNotEqual(wynik["czas_aktualizacji_utc"], wynik["czas_ostatniego_handlu_utc"])
        ceny = {
            "Jupiter": _swieze(100.0, "lite-api.jup.ag"),
            "Binance": _swieze(101.0, "binance"),
            "OKX": _swieze(102.0, "okx"),
            "Kraken": _swieze(103.0, "kraken"),
            "CoinGecko": {
                **wynik,
                "pobrano": time.monotonic(),
                "blad": "",
                "nieudane": False,
            },
        }
        radar = stanowisko.ocen_radar(ceny, teraz=time.monotonic())
        self.assertTrue(radar["swieze"])
        self.assertAlmostEqual(radar["mediana_cex"], 102.0)
        self.assertTrue(radar["coingecko"]["referencyjna"])
        self.assertEqual(radar["coingecko"]["tryb"], "analyst")
        self.assertEqual(radar["coingecko"]["interwal_s"], 600.0)
        wiersz = next(item for item in radar["zrodla"] if item["zrodlo"] == "CoinGecko")
        self.assertTrue(wiersz["referencyjna"])
        self.assertNotIn("CoinGecko", radar["powod_wstrzymania"])
        self.assertIn("DRY_RUN", Path(__file__).with_name("app.py").read_text(encoding="utf-8"))
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")

        os.environ.pop("COINGECKO_REFERENCYJNA", None)
        w_medianie = stanowisko.ocen_radar(ceny, teraz=time.monotonic())
        self.assertAlmostEqual(w_medianie["mediana_cex"], 101.5)
        self.assertFalse(w_medianie["coingecko"]["referencyjna"])
        os.environ.pop("COINGECKO_INTERWAL_S", None)
        self.assertEqual(stanowisko.interwal_coingecko(), 1.5)

    def test_niepoprawny_interwal_coingecko(self):
        os.environ["COINGECKO_DEMO"] = "0"
        for zly in ("0", "-1", "inf", "-inf", "nan", "abc", "600s", "1e309"):
            os.environ["COINGECKO_INTERWAL_S"] = zly
            with self.assertRaises(ValueError):
                stanowisko.interwal_coingecko()
        os.environ["COINGECKO_INTERWAL_S"] = "   "
        self.assertEqual(stanowisko.interwal_coingecko(), 1.5)
        os.environ.pop("COINGECKO_INTERWAL_S", None)
        self.assertEqual(stanowisko.interwal_coingecko(), 1.5)
        os.environ["COINGECKO_DEMO"] = "1"
        self.assertEqual(stanowisko.interwal_coingecko(), 600.0)
        os.environ["COINGECKO_INTERWAL_S"] = " 600 "
        os.environ["COINGECKO_DEMO"] = "0"
        self.assertEqual(stanowisko.interwal_coingecko(), 600.0)
        os.environ["COINGECKO_INTERWAL_S"] = "1.5"
        self.assertEqual(stanowisko.interwal_coingecko(), 1.5)

    def test_diagnostyka_jupiter_zapisuje_wyslanie_i_naglowki_limitu(self):
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        self.assertIn("DRY_RUN", Path(__file__).with_name("app.py").read_text(encoding="utf-8"))
        self.assertEqual(stanowisko.interwal_coingecko(), 1.5)
        obce = {
            "Date": "Wed, 02 Dec 2026 20:00:00 GMT",
            "Retry-After": "3",
            "x-ratelimit-remaining": "1",
            "x-ratelimit-reset": "20",
            "Set-Cookie": "secret=nie-zapisuj",
            "Authorization": "Bearer tajne",
            "X-Api-Key": "klucz-testowy",
        }
        wybrane = stanowisko._naglowki_limitu(obce)
        self.assertEqual(
            {klucz.lower() for klucz in wybrane},
            {"date", "retry-after", "x-ratelimit-remaining", "x-ratelimit-reset"},
        )
        self.assertNotIn("nie-zapisuj", json.dumps(wybrane))
        self.assertNotIn("tajne", json.dumps(wybrane))
        self.assertEqual(
            stanowisko.plan_czekania(
                "Jupiter",
                {"blad": "HTTP 429", "retry_after": 3, "reset_za": 8},
                1,
            ),
            (9.0, "HTTP 429, x-ratelimit-reset plus zapas"),
        )
        self.assertEqual(
            stanowisko.plan_czekania("Jupiter", {"blad": "", "pozostalo": 4}, 0),
            (2.0, "harmonogram 2 s"),
        )

        licznik = {"n": 0}

        def status():
            licznik["n"] += 1
            return 200 if licznik["n"] == 1 else 429

        def naglowki():
            pozostalo = "4" if licznik["n"] == 1 else "0"
            return {
                "Date": "Wed, 02 Dec 2026 20:00:00 GMT",
                "Retry-After": "3",
                "x-ratelimit-remaining": pozostalo,
                "x-ratelimit-reset": str(int(time.time()) + 8),
                "x-ratelimit-limit": "5",
                "Set-Cookie": "secret=nie-zapisuj",
                "Authorization": "Bearer tajne",
            }

        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        port, przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="jupiter", status=status, naglowki=naglowki
        )

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        try:
            stanowisko._diagnostyka.clear()
            pierwszy = self._pobierz_jupiter_lokalnie(port, 0.9)
            time.sleep(2.05)
            drugi = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertAlmostEqual(pierwszy["cena"], 101)
            self.assertTrue(str(drugi.get("blad") or "").startswith("HTTP 429"))
            self.assertEqual(len(przyjecia), 1)
            proby = [item for item in stanowisko._diagnostyka if item["zrodlo"] == "Jupiter"]
            self.assertEqual([item["polaczenie"] for item in proby], ["nowe", "ponowione"])
            self.assertIsNone(proby[0]["odstep_s"])
            self.assertGreaterEqual(proby[1]["odstep_s"], 2.0)
            self.assertEqual(proby[0]["status"], 200)
            self.assertEqual(proby[1]["status"], 429)
            for proba in proby:
                self.assertTrue(proba["wyslano_utc"])
                nazwy = {klucz.lower() for klucz in proba["naglowki_limitu"]}
                self.assertIn("date", nazwy)
                self.assertIn("retry-after", nazwy)
                self.assertTrue(any(nazwa.startswith("x-ratelimit-") for nazwa in nazwy))
                zapis = json.dumps(proba)
                self.assertNotIn("nie-zapisuj", zapis)
                self.assertNotIn("tajne", zapis)
                self.assertNotIn("set-cookie", zapis.lower())
            self.assertEqual(proby[1]["powod_czekania"], "HTTP 429, x-ratelimit-reset plus zapas")
            stanowisko._inflight.add("Jupiter")
            stanowisko._po_pobraniu("Jupiter", _Gotowe(drugi))
            budzet = stanowisko.budzet_jupiter()
            self.assertEqual(budzet["status"], 429)
            self.assertEqual(budzet["polaczenie"], "ponowione")
            self.assertGreaterEqual(budzet["odstep_s"], 2.0)
            self.assertEqual(budzet["powod_czekania"], "HTTP 429, x-ratelimit-reset plus zapas")
            self.assertGreater(budzet["nastepne_zadanie_za_s"], 0)
            self.assertTrue(budzet["nastepne_zadanie_utc"])
            self.assertNotIn("tajne", json.dumps(budzet))
            self.assertNotIn("nie-zapisuj", json.dumps(budzet))
        finally:
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_blokada_lock_nie_skraca_odstepu_request(self):
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.TIMEOUT_POBRANIA_S, 0.9)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        cert, klucz = self._certyfikat_localhost()
        oryginal = self._wlacz_tls_testu(cert)
        odbiory = []
        port, _przyjecia, _ceny, zamknij = self._serwer_utrzymany(
            cert, klucz, 0, False, rodzaj="jupiter", odbiory=odbiory
        )
        puszczony = threading.Event()

        def trzyma_lock():
            with stanowisko._lock:
                puszczony.set()
                time.sleep(0.55)

        watek = threading.Thread(target=trzyma_lock)
        watek.start()
        self.assertTrue(puszczony.wait(1))
        try:
            stanowisko._diagnostyka.clear()
            pierwszy = self._pobierz_jupiter_lokalnie(port, 0.9)
            znacznik = stanowisko._ostatnie_zadanie_jupiter
            self.assertAlmostEqual(pierwszy["cena"], 101)
            self.assertIsNotNone(znacznik)
            self.assertEqual(len(odbiory), 1)
            self.assertLess(odbiory[0] - znacznik, 0.2)
            time.sleep(max(0.0, znacznik + 2.03 - time.monotonic()))
            drugi = self._pobierz_jupiter_lokalnie(port, 0.9)
            self.assertFalse(drugi["nieudane"])
            self.assertEqual(len(odbiory), 2)
            proby = [item for item in stanowisko._diagnostyka if item["zrodlo"] == "Jupiter"]
            self.assertEqual(len(proby), 2)
            odstep_request = odbiory[1] - odbiory[0]
            self.assertGreaterEqual(proby[1]["odstep_s"], 2.0)
            self.assertGreaterEqual(odstep_request, 2.0)
            self.assertAlmostEqual(proby[1]["odstep_s"], odstep_request, delta=0.2)
            self.assertAlmostEqual(proby[1]["odstep_s"], 2.03, delta=0.25)
        finally:
            watek.join(timeout=2)
            self._wylacz_tls_testu(oryginal, zamknij)

    def test_blad_dns_jupiter_pokazuje_harmonogram_nie_poprzednie_429(self):
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.interwal_coingecko(), 1.5)
        self.assertIn("DRY_RUN", Path(__file__).with_name("app.py").read_text(encoding="utf-8"))
        oryginal_info = socket.getaddrinfo
        nastepne = dict(stanowisko._nastepne)
        poprzedni = stanowisko._cache.get("Jupiter")

        def brak_adresow(host, port, family=0, socktype=0, proto=0, flags=0):
            del host, port, family, socktype, proto, flags
            raise socket.gaierror("brak adresu")

        class _Gotowe:
            def __init__(self, wartosc):
                self._wartosc = wartosc

            def result(self):
                return self._wartosc

        socket.getaddrinfo = brak_adresow
        stanowisko._otwieracz_tls = None
        stanowisko._nastepne.pop("Jupiter", None)
        stanowisko._jupiter_slad["powod_czekania"] = "HTTP 429, Retry-After"
        stanowisko._jupiter_slad["wyslano_utc"] = "2026-12-02T20:00:00.000+00:00"
        try:
            wynik = stanowisko._pobierz_zrodlo(
                "Jupiter",
                "https://lite-api.jup.ag/price/v3?ids=" + stanowisko.SOL_MINT,
                "parsuj_jupiter",
                stanowisko.pobierz_z_naglowkami,
                0.9,
            )
            self.assertTrue(wynik["nieudane"])
            self.assertIn("brak adresu", wynik["blad"])
            self.assertEqual(stanowisko._diagnostyka[-1]["etap"], "dns")
            self.assertEqual(stanowisko._diagnostyka[-1]["powod_czekania"], "harmonogram 2 s")
            self.assertEqual(
                stanowisko._jupiter_slad["wyslano_utc"],
                "2026-12-02T20:00:00.000+00:00",
            )
            stanowisko._jupiter_slad["powod_czekania"] = "HTTP 429, Retry-After"
            stanowisko._inflight.add("Jupiter")
            stanowisko._po_pobraniu("Jupiter", _Gotowe(wynik))
            budzet = stanowisko.budzet_jupiter()
            self.assertEqual(budzet["powod_czekania"], "harmonogram 2 s")
            self.assertNotIn("HTTP 429", budzet["powod_czekania"])
            self.assertEqual(stanowisko._jupiter_slad["powod_czekania"], "harmonogram 2 s")
        finally:
            socket.getaddrinfo = oryginal_info
            stanowisko._otwieracz_tls = None
            stanowisko._zamknij_utrzymane()
            stanowisko._nastepne.clear()
            stanowisko._nastepne.update(nastepne)
            if poprzedni is None:
                stanowisko._cache.pop("Jupiter", None)
            else:
                stanowisko._cache["Jupiter"] = poprzedni

    def _ceny_z_wiekiem(self, teraz, wiek, ceny_zrodel, blad="", zrodlo_bledu=""):
        ceny = {}
        for nazwa, cena in ceny_zrodel.items():
            ceny[nazwa] = {
                "cena": cena,
                "pobrano": None if wiek is None else teraz - wiek,
                "blad": blad if nazwa == zrodlo_bledu else "",
                "nieudane": bool(blad) and nazwa == zrodlo_bledu,
                "host": nazwa.lower(),
            }
        return ceny

    def test_validator_blokuje_bledne_i_nieswieze_dane(self):
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.ZRODLA_DECYZJI, ("Jupiter", "Binance", "OKX", "Kraken"))
        teraz = 8000.0
        komplet = {
            "Jupiter": 100.0,
            "Binance": 101.0,
            "OKX": 102.0,
            "Kraken": 103.0,
        }
        przed_pobrania = stanowisko._liczniki["pobrania"]
        przed_cg = stanowisko._liczniki["coingecko_zapytania"]
        swieze = stanowisko.validator(
            self._ceny_z_wiekiem(teraz, stanowisko.SWIEZOSC_S, komplet),
            teraz=teraz,
        )
        self.assertEqual(stanowisko._liczniki["pobrania"], przed_pobrania)
        self.assertEqual(stanowisko._liczniki["coingecko_zapytania"], przed_cg)
        self.assertEqual(swieze["validator"]["kontrola"], "PRZECHODZI")
        self.assertEqual(swieze["validator"]["powod"], "")
        self.assertEqual(swieze["validator"]["prog_s"], 2.5)
        self.assertTrue(swieze["swieze"])
        self.assertIsNotNone(swieze["luka"])

        wywolania = []
        oryginal = stanowisko.tripwire

        def licznik(zlecenie):
            wywolania.append(str(zlecenie.get("akcja")))
            return oryginal(zlecenie)

        stanowisko.tripwire = licznik
        try:
            for nazwa in komplet:
                for zla in (0, -1, float("nan"), float("inf"), None):
                    ceny_zrodel = dict(komplet)
                    ceny_zrodel[nazwa] = zla
                    radar = stanowisko.validator(
                        self._ceny_z_wiekiem(teraz, 0.2, ceny_zrodel),
                        teraz=teraz,
                    )
                    self.assertEqual(radar["validator"]["kontrola"], "BLOKADA", nazwa)
                    self.assertIn(nazwa, radar["validator"]["powod"])
                    self.assertIsNone(decyzja_luki(radar, _shield_bazowy(), 1000.0, teraz=teraz))
            nie_swieze = stanowisko.validator(
                self._ceny_z_wiekiem(teraz, stanowisko.SWIEZOSC_S + 0.001, komplet),
                teraz=teraz,
            )
            self.assertEqual(nie_swieze["validator"]["kontrola"], "BLOKADA")
            self.assertIn("nieświeża", nie_swieze["validator"]["powod"])
            self.assertIn("Jupiter", nie_swieze["validator"]["powod"])
            self.assertIn(
                str(round((stanowisko.SWIEZOSC_S + 0.001) * 1000)),
                nie_swieze["validator"]["powod"],
            )
            self.assertIsNone(decyzja_luki(nie_swieze, _shield_bazowy(), 1000.0, teraz=teraz))
            self.assertEqual(wywolania, [])

            z_bledem = stanowisko.validator(
                self._ceny_z_wiekiem(teraz, 0.4, komplet, blad="HTTP 429", zrodlo_bledu="OKX"),
                teraz=teraz,
            )
            self.assertEqual(z_bledem["validator"]["kontrola"], "BLOKADA")
            self.assertIn("OKX: HTTP 429", z_bledem["validator"]["powod"])
            self.assertIsNone(z_bledem["luka"])
        finally:
            stanowisko.tripwire = oryginal

        os.environ["COINGECKO_DEMO"] = "0"
        os.environ["COINGECKO_INTERWAL_S"] = "600"
        os.environ["COINGECKO_REFERENCYJNA"] = "1"
        self.assertEqual(stanowisko.baza_coingecko(), stanowisko.COINGECKO_PRO_BASE)
        self.assertEqual(stanowisko.naglowek_coingecko(), stanowisko.COINGECKO_NAGLOWEK_PRO)
        self.assertEqual(stanowisko.interwal_coingecko(), 600.0)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        ceny = self._ceny_z_wiekiem(teraz, 0.2, komplet)
        ceny["CoinGecko"] = {
            "cena": None,
            "pobrano": None,
            "blad": "HTTP 429",
            "nieudane": True,
            "host": "pro-api.coingecko.com",
            "tryb": "analyst",
        }
        z_referencja = stanowisko.validator(ceny, teraz=teraz)
        self.assertEqual(z_referencja["validator"]["kontrola"], "PRZECHODZI")
        self.assertEqual(z_referencja["validator"]["powod"], "")
        self.assertNotIn("CoinGecko", z_referencja["powod_wstrzymania"])
        self.assertTrue(z_referencja["coingecko"]["referencyjna"])
        self.assertAlmostEqual(z_referencja["mediana_cex"], 102.0)
        self.assertEqual(z_referencja["coingecko"]["interwal_s"], 600.0)

        os.environ.pop("COINGECKO_REFERENCYJNA", None)
        ceny["CoinGecko"] = {
            "cena": float("nan"),
            "pobrano": teraz,
            "blad": "",
            "nieudane": False,
            "host": "pro-api.coingecko.com",
            "tryb": "analyst",
        }
        bez_referencji = stanowisko.validator(ceny, teraz=teraz)
        self.assertEqual(bez_referencji["validator"]["kontrola"], "PRZECHODZI")
        self.assertNotIn("CoinGecko", bez_referencji["validator"]["powod"])
        self.assertAlmostEqual(bez_referencji["mediana_cex"], 102.0)

    def test_risk_engine_zostawia_limity_i_kontrole(self):
        self.assertEqual(stanowisko.MAX_UDZIAL, 0.35)
        self.assertEqual(stanowisko.MAX_POSLIZG, 0.015)
        self.assertEqual(stanowisko.STOP_LOSS, -0.05)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        kod = Path(stanowisko.__file__).read_text(encoding="utf-8")
        self.assertEqual(kod.count("bramka = tripwire("), 1)
        self.assertIn("def risk_engine(", kod)
        self.assertNotIn("send_transaction", kod)
        self.assertNotIn('wyslano_on_chain = "tak"', kod)

        shield = _shield_bazowy()
        ok, udzial, kwota, bramka = stanowisko.risk_engine(
            {"akcja": "KUP", "udzial": 0.35, "poslizg": 0.015, "stop": -0.05},
            shield,
            0.35,
            350.0,
        )
        self.assertTrue(ok)
        self.assertAlmostEqual(udzial, 0.35)
        self.assertAlmostEqual(kwota, 350.0)
        self.assertIn("35%", bramka["powod"])
        self.assertIn("1,5%", bramka["powod"])
        self.assertIn("−5%", bramka["powod"])

        za_duzy, udzial, kwota, bramka = stanowisko.risk_engine(
            {"akcja": "KUP", "udzial": 0.3500001, "poslizg": 0.015, "stop": -0.05},
            shield,
            0.3500001,
            350.0,
        )
        self.assertFalse(za_duzy)
        self.assertEqual(udzial, 0.0)
        self.assertEqual(kwota, 0.0)
        self.assertIn("35%", bramka["powod"])

        poslizg, _, _, bramka = stanowisko.risk_engine(
            {"akcja": "SPRZEDAJ", "udzial": 0.1, "poslizg": 0.016, "stop": -0.05},
            shield,
            0.1,
            100.0,
        )
        self.assertFalse(poslizg)
        self.assertIn("1,5%", bramka["powod"])

        stop, _, _, bramka = stanowisko.risk_engine(
            {"akcja": "KUP", "udzial": 0.1, "poslizg": 0.015, "stop": -0.06},
            shield,
            0.1,
            100.0,
        )
        self.assertFalse(stop)
        self.assertIn("−5%", bramka["powod"])

        wyplata, udzial, kwota, bramka = stanowisko.risk_engine(
            {"akcja": "WYPLATA", "udzial": 0.1, "poslizg": 0.015, "stop": -0.05},
            shield,
            0.1,
            100.0,
        )
        self.assertFalse(wyplata)
        self.assertEqual(udzial, 0.0)
        self.assertEqual(kwota, 0.0)
        self.assertIn("Nigdy nie wypłacamy", bramka["powod"])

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
        zablokowane, udzial, kwota, bramka = stanowisko.risk_engine(
            {"akcja": "KUP", "udzial": 0.05, "poslizg": 0.015, "stop": -0.05},
            honeypot,
            0.05,
            50.0,
        )
        self.assertFalse(zablokowane)
        self.assertEqual(udzial, 0.0)
        self.assertIn("BLOKADA", bramka["powod"])
        self.assertIn("Shield", bramka["powod"])

        wywolania = []
        oryginal = stanowisko.tripwire

        def licznik(zlecenie):
            wywolania.append(str(zlecenie.get("akcja")))
            return oryginal(zlecenie)

        stanowisko.tripwire = licznik
        try:
            radar = _radar(100.0, (102.0, 102.0, 102.0))
            wiersz = decyzja_luki(radar, shield, 1000.0, teraz=9100.0)
            self.assertEqual(wiersz["status"], "ZATWIERDZONA_NIEWYSLANA")
            self.assertLessEqual(float(wiersz["udzial_kapitalu"]), 0.35)
            self.assertAlmostEqual(float(wiersz["poslizg_max"]), 0.015)
            self.assertAlmostEqual(float(wiersz["stop_loss"]), -0.05)
            self.assertEqual(wiersz["wyslano_on_chain"], "nie")
            self.assertEqual(wiersz["_risk"]["kontrola"], "PRZEPUSZCZA")
            odrzucone = decyzja_luki(
                _radar(104.0, (100.0, 100.0, 100.0)),
                honeypot,
                1000.0,
                teraz=9300.0,
            )
            self.assertEqual(odrzucone["status"], "ODRZUCONA")
            self.assertEqual(odrzucone["udzial_kapitalu"], "0.0000")
            self.assertEqual(odrzucone["wyslano_on_chain"], "nie")
            self.assertEqual(odrzucone["_risk"]["kontrola"], "BLOKADA")
            self.assertIn("Shield", odrzucone["uzasadnienie"])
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
                },
                _shield_czysty(),
                None,
                False,
                "kupna 80, sprzedaż 20",
            )
            czysta = decyzja_monety(moneta, 2000.0, teraz=9400.0)
            self.assertEqual(czysta["status"], "ZATWIERDZONA_NIEWYSLANA")
            self.assertLessEqual(float(czysta["udzial_kapitalu"]), 0.35)
            self.assertEqual(czysta["wyslano_on_chain"], "nie")
            moneta["shield"] = honeypot
            moneta_blok = decyzja_monety(moneta, 2000.0, teraz=9400.0 + 120.0)
            self.assertEqual(moneta_blok["status"], "ODRZUCONA")
            self.assertEqual(moneta_blok["udzial_kapitalu"], "0.0000")
            self.assertGreaterEqual(len(wywolania), 4)
            self.assertNotIn("WYPLATA", wywolania)
        finally:
            stanowisko.tripwire = oryginal

        html = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn('id="validator-karta"', html)
        self.assertIn('id="risk-karta"', html)
        self.assertIn("Validator:", html)
        self.assertIn("Risk Engine:", html)
        for nazwa in (
            "Radar",
            "Shield",
            "Trigger",
            "Orca",
            "Tripwire",
            "Harvest",
            "Pulse",
            "Conductor",
        ):
            self.assertIn(nazwa, html)
        self.assertIn("DRY_RUN", html)
        self.assertIn("powod_czekania", html)

        kopia = dict(stanowisko._cache)
        try:
            stanowisko._cache.clear()
            stanowisko._cache.update(self._ceny_z_wiekiem(
                time.monotonic(),
                stanowisko.SWIEZOSC_S + 1.0,
                {
                    "Jupiter": 100.0,
                    "Binance": 102.0,
                    "OKX": 102.0,
                    "Kraken": 102.0,
                },
            ))
            stanowisko._cykl_cen()
            widok = stanowisko.snapshot()
        finally:
            stanowisko._cache.clear()
            stanowisko._cache.update(kopia)
        self.assertEqual(widok["radar"]["validator"]["kontrola"], "BLOKADA")
        self.assertIn("nieświeża", widok["radar"]["validator"]["powod"])
        self.assertEqual(widok["risk"]["kontrola"], "BLOKADA")
        self.assertIn(widok["radar"]["validator"]["powod"], widok["risk"]["powod"])
        self.assertEqual(widok["risk"]["udzial_max"], 0.35)
        self.assertEqual(widok["risk"]["poslizg_max"], 0.015)
        self.assertEqual(widok["risk"]["stop_loss"], -0.05)
        self.assertEqual(widok["risk"]["wyplaty"], "ZAKAZANE")
        self.assertEqual(widok["risk"]["wyslano_on_chain"], "nie")
        nazwy = [agent["nazwa"] for agent in widok["agenci"]]
        self.assertIn("Validator", nazwy)
        self.assertIn("Risk Engine", nazwy)
        validator = next(agent for agent in widok["agenci"] if agent["nazwa"] == "Validator")
        self.assertEqual(validator["stan"], "BLOKADA")
        self.assertIn(widok["radar"]["validator"]["powod"], validator["tekst"])
        self.assertIn("jupiter_budzet", widok["radar"])
        self.assertIn("pomiar_swiezosci", widok)
        self.assertIn("diagnostyka_pobrania", widok)

    def test_zlecenie_probne_respektuje_blokade_validatora(self):
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        teraz = 12000.0
        wiek = stanowisko.SWIEZOSC_S + 0.6
        radar = stanowisko.validator(
            self._ceny_z_wiekiem(
                teraz,
                wiek,
                {"Jupiter": 100.0, "Binance": 102.0, "OKX": 102.0, "Kraken": 102.0},
            ),
            teraz=teraz,
        )
        self.assertEqual(radar["validator"]["kontrola"], "BLOKADA")
        self.assertGreater(radar["jupiter_wiek_ms"], int(stanowisko.SWIEZOSC_S * 1000))
        self.assertIn("nieświeża", radar["validator"]["powod"])
        sciezka = Path(self._tmp.name) / "probne-blokada.csv"
        wiersz = zlecenie_probne(
            akcja="KUP",
            udzial=0.05,
            sciezka=sciezka,
            shield=_shield_bazowy(),
            radar=radar,
            kapital=1000.0,
            czytaj_stan=False,
        )
        self.assertEqual(wiersz["status"], "ODRZUCONA")
        self.assertEqual(wiersz["udzial_kapitalu"], "0.0000")
        self.assertEqual(wiersz["kwota_usd"], "0.00")
        self.assertEqual(wiersz["wyslano_on_chain"], "nie")
        self.assertIn(radar["validator"]["powod"], wiersz["uzasadnienie"])
        self.assertIn("DRY_RUN", wiersz["uzasadnienie"])
        with sciezka.open(encoding="utf-8", newline="") as handle:
            zapis = list(csv.DictReader(handle))
        self.assertEqual(len(zapis), 1)
        self.assertEqual(zapis[0]["status"], "ODRZUCONA")
        self.assertEqual(zapis[0]["kwota_usd"], "0.00")
        self.assertIn(radar["validator"]["powod"], zapis[0]["uzasadnienie"])
        self.assertEqual(zapis[0]["wyslano_on_chain"], "nie")

    def test_risk_engine_sprawdza_udzial_przekazany_do_zapisu(self):
        self.assertEqual(stanowisko.MAX_UDZIAL, 0.35)
        self.assertEqual(stanowisko.MAX_POSLIZG, 0.015)
        self.assertEqual(stanowisko.STOP_LOSS, -0.05)
        shield = _shield_bazowy()
        ok, udzial, kwota, bramka = stanowisko.risk_engine(
            {"akcja": "KUP", "udzial": 0.1, "poslizg": 0.015, "stop": -0.05},
            shield,
            0.9,
            900.0,
        )
        self.assertFalse(ok)
        self.assertEqual(udzial, 0.0)
        self.assertEqual(kwota, 0.0)
        self.assertIn("się nie zgadzają", bramka["powod"])
        self.assertNotIn("Limity spełnione", bramka["powod"])
        zgodny, udzial, kwota, bramka = stanowisko.risk_engine(
            {"akcja": "KUP", "udzial": 0.1, "poslizg": 0.015, "stop": -0.05},
            shield,
            0.1,
            100.0,
        )
        self.assertTrue(zgodny)
        self.assertAlmostEqual(udzial, 0.1)
        self.assertAlmostEqual(kwota, 100.0)
        self.assertIn("Limity spełnione", bramka["powod"])

    def test_risk_karta_przy_cooldownie_i_blokadzie_shield(self):
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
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
        self.assertEqual(honeypot["werdykt"], "BLOKADA")
        kopia = dict(stanowisko._cache)
        monety = stanowisko._state["monety"]
        try:
            def wstaw_ceny():
                stanowisko._cache.clear()
                stanowisko._cache.update(self._ceny_z_wiekiem(
                    time.monotonic(),
                    0.1,
                    {"Jupiter": 100.0, "Binance": 102.0, "OKX": 102.0, "Kraken": 102.0},
                ))

            stanowisko._state["monety"] = [{
                "bazowy": True,
                "nazwa": "SOL",
                "shield": _shield_bazowy(),
                "rynek": {},
                "wymiary": {},
            }]
            wstaw_ceny()
            pierwsza = stanowisko._cykl_cen()
            self.assertIsNotNone(pierwsza)
            self.assertEqual(pierwsza["status"], "ZATWIERDZONA_NIEWYSLANA")
            self.assertEqual(pierwsza["wyslano_on_chain"], "nie")
            self.assertEqual(stanowisko.snapshot()["risk"]["kontrola"], "PRZEPUSZCZA")
            stanowisko._state["monety"][0]["shield"] = honeypot
            wstaw_ceny()
            druga = stanowisko._cykl_cen()
            self.assertIsNone(druga)
            widok = stanowisko.snapshot()
        finally:
            stanowisko._cache.clear()
            stanowisko._cache.update(kopia)
            stanowisko._state["monety"] = monety
        self.assertEqual(widok["risk"]["kontrola"], "BLOKADA")
        self.assertIn("Shield", widok["risk"]["powod"])
        self.assertIn("BLOKADA", widok["risk"]["powod"])
        self.assertEqual(widok["risk"]["udzial_max"], 0.35)
        self.assertEqual(widok["risk"]["wyslano_on_chain"], "nie")
        self.assertEqual(widok["risk"]["wyplaty"], "ZAKAZANE")
        karta = next(agent for agent in widok["agenci"] if agent["nazwa"] == "Risk Engine")
        self.assertEqual(karta["stan"], "BLOKADA")
        self.assertIn("Shield", karta["tekst"])
        self.assertIn(widok["risk"]["powod"], karta["tekst"])

    def test_zlecenie_probne_blokuje_pusty_radar_i_przechodzi_przy_swiezym(self):
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        sciezka = Path(self._tmp.name) / "pusty-radar.csv"
        puste = zlecenie_probne(
            akcja="KUP",
            udzial=0.05,
            sciezka=sciezka,
            shield=_shield_bazowy(),
            radar={},
            kapital=1000.0,
            czytaj_stan=False,
        )
        self.assertEqual(puste["status"], "ODRZUCONA")
        self.assertEqual(puste["udzial_kapitalu"], "0.0000")
        self.assertEqual(puste["kwota_usd"], "0.00")
        self.assertEqual(puste["wyslano_on_chain"], "nie")
        self.assertIn("brak danych SOL", puste["uzasadnienie"])
        self.assertIn("DRY_RUN", puste["uzasadnienie"])
        bez_kontroli = zlecenie_probne(
            akcja="KUP",
            udzial=0.05,
            sciezka=sciezka,
            shield=_shield_bazowy(),
            radar={"swieze": True},
            kapital=1000.0,
            czytaj_stan=False,
        )
        self.assertEqual(bez_kontroli["status"], "ODRZUCONA")
        self.assertEqual(bez_kontroli["kwota_usd"], "0.00")
        self.assertIn("brak zakończonej kontroli", bez_kontroli["uzasadnienie"])
        teraz = time.monotonic()
        swiezy = stanowisko.validator(
            self._ceny_z_wiekiem(
                teraz,
                0.2,
                {"Jupiter": 100.0, "Binance": 100.2, "OKX": 100.2, "Kraken": 100.2},
            ),
            teraz=teraz,
        )
        self.assertEqual(swiezy["validator"]["kontrola"], "PRZECHODZI")
        zgodne = zlecenie_probne(
            akcja="KUP",
            udzial=0.05,
            sciezka=sciezka,
            shield=_shield_bazowy(),
            radar=swiezy,
            kapital=1000.0,
            czytaj_stan=False,
        )
        self.assertEqual(zgodne["status"], "ZATWIERDZONA_NIEWYSLANA")
        self.assertEqual(zgodne["wyslano_on_chain"], "nie")
        self.assertAlmostEqual(float(zgodne["udzial_kapitalu"]), 0.05)
        self.assertAlmostEqual(float(zgodne["kwota_usd"]), 50.0)
        with sciezka.open(encoding="utf-8", newline="") as handle:
            zapis = list(csv.DictReader(handle))
        self.assertEqual(len(zapis), 3)
        self.assertEqual(zapis[0]["status"], "ODRZUCONA")
        self.assertEqual(zapis[1]["status"], "ODRZUCONA")
        self.assertEqual(zapis[2]["status"], "ZATWIERDZONA_NIEWYSLANA")
        self.assertTrue(all(wiersz["wyslano_on_chain"] == "nie" for wiersz in zapis))

    def test_risk_engine_odrzuca_rozbiezne_udzialy(self):
        self.assertEqual(stanowisko.MAX_UDZIAL, 0.35)
        self.assertEqual(stanowisko.WYSLANO_ON_CHAIN, "nie")
        shield = _shield_bazowy()
        ok, udzial, kwota, bramka = stanowisko.risk_engine(
            {"akcja": "KUP", "udzial": 0.3, "poslizg": 0.015, "stop": -0.05},
            shield,
            0.1,
            100.0,
        )
        self.assertFalse(ok)
        self.assertEqual(udzial, 0.0)
        self.assertEqual(kwota, 0.0)
        self.assertIn("się nie zgadzają", bramka["powod"])
        self.assertNotIn("Limity spełnione", bramka["powod"])
        zgodny, udzial, kwota, bramka = stanowisko.risk_engine(
            {"akcja": "KUP", "udzial": 0.1, "poslizg": 0.015, "stop": -0.05},
            shield,
            0.1,
            100.0,
        )
        self.assertTrue(zgodny)
        self.assertAlmostEqual(udzial, 0.1)
        self.assertAlmostEqual(kwota, 100.0)
        self.assertIn("Limity spełnione", bramka["powod"])
        kod = Path(stanowisko.__file__).read_text(encoding="utf-8")
        self.assertNotIn("return max(ze_zlecenia, z_zapisu)", kod)
        self.assertIn("DRY_RUN", Path(__file__).with_name("app.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
