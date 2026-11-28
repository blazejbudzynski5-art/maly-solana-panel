import csv
import os
import socket
import ssl
import tempfile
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
            stanowisko.czekanie_po_odpowiedzi(
                "Jupiter",
                {"blad": "", "pozostalo": 1, "reset_za": 2.744},
                0,
            ),
            3.744,
        )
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
        self.assertEqual(wywolania[0], socket.AF_INET)
        self.assertEqual(adresy[0][0], socket.AF_INET)
        self.assertEqual(adresy[-1][0], socket.AF_INET6)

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


if __name__ == "__main__":
    unittest.main()
