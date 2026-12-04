"""Offline tests for the On-chain Solana agent. No network and no .env."""

import inspect
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError

import onchain_solana
import stanowisko
import zaufanie_ceny
from stanowisko import SOL_MINT, SWIEZOSC_S, WYSLANO_ON_CHAIN

T0 = 1_700_000_100
SLOT = 341_197_000
CZAS_BLOKU = 1_700_000_000


def _rpc(wynik=None, error=None, z_result=True):
    payload = {"jsonrpc": "2.0", "id": 1}
    if error is not None:
        payload["error"] = error
        return payload
    if z_result:
        payload["result"] = wynik
    return payload


def _metoda(data):
    return json.loads(data.decode("utf-8"))["method"]


def _params(data):
    return json.loads(data.decode("utf-8"))["params"]


class TestOnchainSolana(unittest.TestCase):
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
        stanowisko.reset_onchain_solana()
        stanowisko.reset_quant_candle()
        stanowisko.reset_strategy_researcher()
        stanowisko.reset_sniper()
        stanowisko._zamknij_utrzymane()
        stanowisko._ostatnie_zadanie_kraken = None
        stanowisko._cooldown.clear()
        zaufanie_ceny.wyczysc_pamiec()
        self._oryg_odczyt = zaufanie_ceny.odczyt
        self._oryg_mono = stanowisko.time.monotonic

    def tearDown(self):
        zaufanie_ceny.odczyt = self._oryg_odczyt
        stanowisko.time.monotonic = self._oryg_mono
        zaufanie_ceny.wyczysc_pamiec()

    def _cztery(self, url, timeout=1):
        if "mainnet-beta.solana.com" in url:
            raise AssertionError("porównanie cen nie woła RPC: " + url)
        if "OHLC" in url:
            raise AssertionError("porównanie cen nie woła OHLC: " + url)
        if "jup.ag" in url:
            return {SOL_MINT: {"usdPrice": 100}}
        if "binance" in url:
            return {"price": "101"}
        if "okx.com" in url:
            return {"data": [{"last": "102"}]}
        if "kraken.com" in url:
            return {"error": [], "result": {"SOLUSD": {"c": ["103", "1"]}}}
        raise AssertionError(url)

    def _wstaw_ceny(self, jup, cex, wiek=0.1):
        teraz = time.monotonic()
        ceny = {
            "Jupiter": {
                "cena": jup,
                "pobrano": teraz - wiek,
                "blad": "",
                "nieudane": False,
                "host": "lite-api.jup.ag",
            },
        }
        for nazwa, cena in zip(("Binance", "OKX", "Kraken"), cex):
            ceny[nazwa] = {
                "cena": cena,
                "pobrano": teraz - wiek,
                "blad": "",
                "nieudane": False,
                "host": nazwa.lower(),
            }
        stanowisko._cache.clear()
        stanowisko._cache.update(ceny)
        return ceny

    def _klient(self, slot=_rpc(SLOT), czas=_rpc(CZAS_BLOKU), wywolania=None):
        wywolania = [] if wywolania is None else wywolania

        def otwieracz(url, data=None, timeout=1):
            wywolania.append({
                "url": url,
                "metoda": _metoda(data),
                "params": _params(data),
                "timeout": timeout,
            })
            self.assertNotIn("api-key", url.lower())
            self.assertNotIn("?", url)
            metoda = _metoda(data)
            if metoda == "getSlot":
                self.assertEqual(_params(data), [{"commitment": "confirmed"}])
                return slot
            if metoda == "getBlockTime":
                return czas
            raise AssertionError(metoda)

        return otwieracz, wywolania

    def _zabron_pobierania_pul(self):
        def boom(*_a, **_k):
            raise AssertionError("On-chain Solana nie pobiera zakładki pul")
        zaufanie_ceny.odczyt = boom

    def test_zrodlo_to_publiczny_rpc_bez_klucza(self):
        self.assertEqual(onchain_solana.RPC_URL, stanowisko._RPC)
        self.assertEqual(onchain_solana.RPC_URL, "https://api.mainnet-beta.solana.com")
        self.assertEqual(onchain_solana.COMMITMENT, "confirmed")
        self.assertEqual(onchain_solana.MAX_ZADAN_RPC, 2)
        self.assertEqual(onchain_solana.INTERWAL_S, 60.0)
        self.assertEqual(onchain_solana.PROG_NIEAKTUALNE_S, 120.0)
        self.assertEqual(onchain_solana.WSOL_MINT, SOL_MINT)
        self.assertNotIn("On-chain Solana", [item[0] for item in stanowisko.SPECYFIKACJE])
        self.assertIn("On-chain Solana", stanowisko.AGENCI)
        self.assertEqual(stanowisko.AGENCI.count("On-chain Solana"), 1)
        self.assertEqual(SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(WYSLANO_ON_CHAIN, "nie")
        kod = Path(onchain_solana.__file__).read_text(encoding="utf-8")
        self.assertNotIn("sendTransaction", kod)
        self.assertNotIn("send_transaction", kod)
        self.assertNotIn("sign_transaction", kod)
        self.assertNotIn("requestAirdrop", kod)
        self.assertNotIn("execution_trader", kod)
        self.assertNotIn("decyzja_luki", kod)
        self.assertNotIn("zapisz_decyzje", kod)
        self.assertNotIn("coingecko.com", kod)

    def test_poprawna_odpowiedz_rpc(self):
        self._zabron_pobierania_pul()
        otwieracz, wywolania = self._klient()
        widok = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, wymus=True, teraz=T0
        )
        self.assertEqual(len(wywolania), 2)
        self.assertEqual(wywolania[0]["metoda"], "getSlot")
        self.assertEqual(wywolania[1]["metoda"], "getBlockTime")
        self.assertEqual(wywolania[1]["params"], [SLOT])
        self.assertEqual(widok["status"], "ok")
        self.assertEqual(widok["slot"], SLOT)
        self.assertEqual(widok["commitment"], "confirmed")
        self.assertEqual(widok["zrodlo"], "Solana RPC publiczny odczyt")
        self.assertEqual(widok["zrodlo_adres"], "https://api.mainnet-beta.solana.com")
        self.assertEqual(widok["czas_bloku_unix"], CZAS_BLOKU)
        self.assertEqual(widok["czas_pobrania_unix"], T0)
        self.assertNotEqual(widok["czas_bloku_unix"], widok["czas_pobrania_unix"])
        self.assertEqual(widok["zadania_rpc"], 2)
        self.assertTrue(widok["dry_run"])
        self.assertEqual(widok["wyslano_on_chain"], "nie")
        self.assertTrue(widok["nie_jest_sygnalem"])
        self.assertTrue(widok["nie_blokuje_handlu"])

    def test_blad_jsonrpc(self):
        error = {"code": -32600, "message": "Invalid request"}
        otwieracz, wywolania = self._klient(slot=_rpc(error=error))
        widok = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, wymus=True, teraz=T0
        )
        self.assertEqual(len(wywolania), 1)
        self.assertEqual(wywolania[0]["metoda"], "getSlot")
        self.assertEqual(widok["status"], "blad_rpc")
        self.assertIn("JSON-RPC", widok["powod"])
        self.assertIn("-32600", widok["powod"])
        self.assertIsNone(widok["slot"])
        self.assertIsNone(widok["czas_bloku_unix"])
        self.assertIn("getBlockTime nie wywołano", widok["powod_czasu_bloku"])

    def test_brak_result(self):
        otwieracz, wywolania = self._klient(slot=_rpc(z_result=False))
        widok = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, wymus=True, teraz=T0
        )
        self.assertEqual(len(wywolania), 1)
        self.assertEqual(widok["status"], "blad_rpc")
        self.assertIn("nie ma pola result", widok["powod"])
        self.assertIsNone(widok["slot"])
        self.assertIsNone(widok["czas_bloku_utc"])
        self.assertIsNotNone(widok["czas_pobrania_utc"])

    def test_niepoprawny_slot(self):
        for zly in (-1, 1.5, True, "abc", None, {}, []):
            with self.subTest(slot=zly):
                otwieracz, wywolania = self._klient(slot=_rpc(zly))
                widok = stanowisko.pobierz_onchain_raz(
                    otwieracz=otwieracz, wymus=True, teraz=T0
                )
                self.assertEqual(len(wywolania), 1, zly)
                self.assertEqual(widok["status"], "blad_rpc")
                self.assertIn("niepoprawny slot", widok["powod"])
                self.assertIsNone(widok["slot"])
                self.assertIsNone(widok["czas_bloku_unix"])
                stanowisko.reset_onchain_solana()

    def test_brak_czasu_bloku_nie_jest_czasem_pobrania(self):
        otwieracz, wywolania = self._klient(czas=_rpc(None))
        widok = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, wymus=True, teraz=T0
        )
        self.assertEqual(len(wywolania), 2)
        self.assertEqual(widok["slot"], SLOT)
        self.assertIsNone(widok["czas_bloku_unix"])
        self.assertIsNone(widok["czas_bloku_utc"])
        self.assertEqual(widok["czas_pobrania_unix"], T0)
        self.assertNotEqual(widok["czas_bloku_utc"], widok["czas_pobrania_utc"])
        self.assertIn("null", widok["powod_czasu_bloku"])
        self.assertNotIn("zastęp", widok["powod_czasu_bloku"].lower())
        self.assertEqual(widok["status"], "ok")
        self.assertNotEqual(widok["status"], "blad_rpc")
        etykieta, _tekst = onchain_solana.stan_agenta(widok)
        self.assertEqual(etykieta, "AKTYWNY")
        self.assertFalse(onchain_solana.czy_blad_czasu_bloku(_rpc(None)))

    def test_rozdzielenie_czasu_bloku_i_pobrania(self):
        widok = onchain_solana.zbuduj_widok(
            slot_payload=_rpc(SLOT),
            czas_bloku_payload=_rpc(CZAS_BLOKU),
            zadania_rpc=2,
            metody=["getSlot", "getBlockTime"],
            czas_pobrania_unix=T0,
            teraz=T0,
        )
        self.assertEqual(widok["czas_bloku_unix"], CZAS_BLOKU)
        self.assertEqual(widok["czas_pobrania_unix"], T0)
        self.assertNotEqual(widok["czas_bloku_utc"], widok["czas_pobrania_utc"])
        self.assertEqual(widok["wiek_s"], 0.0)
        self.assertIn("od czasu pobrania", widok["regula_aktualnosci"])
        self.assertIn("nie jest zastępowany czasem pobrania", widok["regula_aktualnosci"])

    def test_statusy_brak_blad_nieaktualne(self):
        pusty = onchain_solana.pusty_widok()
        self.assertEqual(pusty["status"], "brak_danych")
        blad = onchain_solana.zbuduj_widok(
            slot_payload=_rpc(error={"code": -32004, "message": "Block not available for slot 150"}),
            czas_pobrania_unix=T0,
            teraz=T0,
        )
        self.assertEqual(blad["status"], "blad_rpc")
        ok = onchain_solana.zbuduj_widok(
            slot_payload=_rpc(SLOT),
            czas_bloku_payload=_rpc(CZAS_BLOKU),
            czas_pobrania_unix=T0,
            teraz=T0,
        )
        self.assertEqual(ok["status"], "ok")
        stary = onchain_solana.odswiez_wiek(ok, T0 + 121)
        self.assertEqual(stary["status"], "nieaktualne")
        self.assertIn("120", stary["powod"])
        self.assertEqual(stary["czas_bloku_unix"], CZAS_BLOKU)
        self.assertNotEqual(pusty["status"], blad["status"])
        self.assertNotEqual(blad["status"], stary["status"])
        self.assertNotEqual(pusty["status"], stary["status"])

    def test_harmonogram_i_limit_zadan(self):
        wywolania = []
        otwieracz, wywolania = self._klient(wywolania=wywolania)
        pierwszy = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, wymus=True, teraz=T0
        )
        self.assertEqual(len(wywolania), 2)
        self.assertEqual(pierwszy["zadania_rpc"], 2)
        drugi = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, wymus=False, teraz=T0
        )
        self.assertEqual(len(wywolania), 2)
        self.assertEqual(drugi["slot"], SLOT)
        self.assertLessEqual(drugi["zadania_rpc"], 2)
        self.assertEqual(onchain_solana.INTERWAL_S, 60.0)
        self.assertEqual(stanowisko.INTERWAL_POBRANIA_ONCHAIN_S, 60.0)
        kod = inspect.getsource(stanowisko.pobierz_onchain_raz)
        self.assertNotIn("while True", kod)
        self.assertNotIn("for _ in range", kod)
        self.assertIn("MAX_ZADAN_RPC", kod)

    def test_limit_czasu_cyklu_nie_wywoluje_drugiego_rpc(self):
        wywolania = []
        czasy = {"t": 0.0}

        def fake_mono():
            return czasy["t"]

        def otwieracz(url, data=None, timeout=1):
            wywolania.append(_metoda(data))
            if _metoda(data) == "getSlot":
                czasy["t"] += 3.0
                return _rpc(SLOT)
            raise AssertionError("getBlockTime nie idzie po wyczerpaniu limitu")

        stanowisko.time.monotonic = fake_mono
        widok = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, timeout=2.2, wymus=True, teraz=T0
        )
        self.assertEqual(wywolania, ["getSlot"])
        self.assertEqual(widok["slot"], SLOT)
        self.assertIsNone(widok["czas_bloku_unix"])
        self.assertIn("limit czasu cyklu", widok["powod_czasu_bloku"])
        self.assertEqual(widok["zadania_rpc"], 1)
        self.assertEqual(widok["status"], "blad_rpc")
        etykieta, tekst = onchain_solana.stan_agenta(widok)
        self.assertEqual(etykieta, "BLAD")
        self.assertNotEqual(etykieta, "AKTYWNY")
        self.assertIn(str(SLOT), tekst)

    def test_klient_rpc_onchain_nie_ponawia_po_typeerror(self):
        wywolania = []

        def klient(url, data=None, timeout=1):
            wywolania.append({"url": url, "data": data, "timeout": timeout})
            raise TypeError("wewnętrzny błąd klienta")

        with self.assertRaises(TypeError):
            stanowisko._klient_rpc_onchain(
                klient, "https://api.mainnet-beta.solana.com", b"{}", 0.4
            )
        self.assertEqual(len(wywolania), 1)
        self.assertEqual(wywolania[0]["data"], b"{}")
        self.assertAlmostEqual(wywolania[0]["timeout"], 0.4)

        widziane = []

        def tylko_url(url):
            widziane.append(url)
            return {"ok": True}

        self.assertEqual(
            stanowisko._klient_rpc_onchain(
                tylko_url, "https://rpc.example", b"{}", 0.4
            ),
            {"ok": True},
        )
        self.assertEqual(widziane, ["https://rpc.example"])

        wywolania.clear()
        widok = stanowisko.pobierz_onchain_raz(
            otwieracz=klient, wymus=True, teraz=T0
        )
        self.assertEqual(len(wywolania), 1)
        self.assertEqual(widok["zadania_rpc"], 1)
        self.assertEqual(widok["status"], "blad_rpc")
        self.assertIsNone(widok["slot"])

    def test_wolny_odczyt_body_przerywa_w_deadline(self):
        cialo = json.dumps({"jsonrpc": "2.0", "id": 1, "result": SLOT}).encode()
        przerwa = 0.08
        budzet = 0.12
        self.assertGreater(przerwa * len(cialo), 0.8)
        kod = inspect.getsource(stanowisko._pobierz_rpc_onchain)
        self.assertIn("_odczytaj_odpowiedz", kod)
        self.assertIn("_otwieracz_rpc_onchain", kod)
        self.assertNotIn("_pobierz_utrzymane", kod)
        self.assertNotIn("_pobierz_binance", kod)
        self.assertNotIn("odpowiedz.read(", kod)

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
        t0 = time.monotonic()
        with self.assertRaises((stanowisko._KoniecCzasu, TimeoutError, URLError)):
            stanowisko._pobierz_rpc_onchain(
                f"http://127.0.0.1:{port}/",
                data=b'{"jsonrpc":"2.0","id":1,"method":"getSlot"}',
                timeout=budzet,
            )
        elapsed = time.monotonic() - t0
        watek.join(timeout=3)
        self.assertLess(elapsed, 0.45)
        self.assertGreater(elapsed, 0.05)
        self.assertLess(wyslane["n"], len(cialo))
        self.assertIsNot(
            stanowisko._otwieracz_rpc_onchain(),
            stanowisko._otwieracz_http(),
        )

    def test_blad_drugiego_rpc_zachowuje_slot_i_nie_jest_ok(self):
        error = {
            "code": -32004,
            "message": "Block not available for slot 341197000",
        }
        otwieracz, wywolania = self._klient(czas=_rpc(error=error))
        widok = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, wymus=True, teraz=T0
        )
        self.assertEqual(len(wywolania), 2)
        self.assertEqual(wywolania[1]["metoda"], "getBlockTime")
        self.assertEqual(widok["status"], "blad_rpc")
        self.assertEqual(widok["slot"], SLOT)
        self.assertIsNone(widok["czas_bloku_unix"])
        self.assertIn("-32004", widok["powod_czasu_bloku"])
        self.assertIn("Block not available", widok["powod"])
        self.assertIn("Block not available", widok["powod_czasu_bloku"])
        etykieta, tekst = onchain_solana.stan_agenta(widok)
        self.assertEqual(etykieta, "BLAD")
        self.assertNotEqual(etykieta, "AKTYWNY")
        self.assertIn(str(SLOT), tekst)
        self.assertIn("Block not available", tekst)
        self.assertTrue(onchain_solana.czy_blad_czasu_bloku(_rpc(error=error)))
        self.assertFalse(onchain_solana.czy_blad_czasu_bloku(_rpc(None)))

        stanowisko.reset_onchain_solana()
        wywolania_exc = []

        def drugi_rzuca(url, data=None, timeout=1):
            del url, timeout
            wywolania_exc.append(_metoda(data))
            if _metoda(data) == "getSlot":
                return _rpc(SLOT)
            raise URLError("getBlockTime zerwany")

        widok_exc = stanowisko.pobierz_onchain_raz(
            otwieracz=drugi_rzuca, wymus=True, teraz=T0
        )
        self.assertEqual(wywolania_exc, ["getSlot", "getBlockTime"])
        self.assertEqual(widok_exc["status"], "blad_rpc")
        self.assertEqual(widok_exc["slot"], SLOT)
        self.assertIsNone(widok_exc["czas_bloku_unix"])
        self.assertIn("getBlockTime", widok_exc["powod_czasu_bloku"])
        etykieta_exc, tekst_exc = onchain_solana.stan_agenta(widok_exc)
        self.assertEqual(etykieta_exc, "BLAD")
        self.assertIn(str(SLOT), tekst_exc)

    def test_awaria_albo_wolne_rpc_nie_blokuje_porownania_cen(self):
        bramka = threading.Event()
        wywolania = []

        def wolne_rpc(url, data=None, timeout=1):
            wywolania.append(url)
            bramka.wait(2.0)
            raise URLError("wolne rpc")

        watek = threading.Thread(
            target=stanowisko.pobierz_onchain_raz,
            kwargs={"otwieracz": wolne_rpc, "timeout": 1.5, "wymus": True},
        )
        watek.start()
        try:
            t0 = time.monotonic()
            ceny = stanowisko.pobierz_ceny_raz(otwieracz=self._cztery, timeout=0.8)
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
        radar = stanowisko.validator(ceny, teraz=time.monotonic())
        self.assertTrue(radar["swieze"])
        self.assertEqual(radar["validator"]["kontrola"], "PRZECHODZI")
        widok = stanowisko.widok_onchain_solana()
        self.assertEqual(widok["status"], "blad_rpc")
        self.assertTrue(any("solana.com" in url for url in wywolania))
        kod_cyklu = inspect.getsource(stanowisko._cykl_cen)
        self.assertNotIn("pobierz_onchain_raz", kod_cyklu)
        self.assertNotIn("getSlot", kod_cyklu)
        self.assertNotIn("getBlockTime", kod_cyklu)

    def test_snapshot_nie_wykonuje_http(self):
        self._zabron_pobierania_pul()
        wywolania = []
        otwieracz, wywolania = self._klient(wywolania=wywolania)
        teraz = int(datetime.now(timezone.utc).timestamp())
        wynik = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, wymus=True, teraz=teraz
        )
        self.assertEqual(wynik["status"], "ok")
        self.assertEqual(len(wywolania), 2)
        widok = stanowisko.snapshot()
        self.assertEqual(len(wywolania), 2)
        self.assertEqual(widok["onchain_solana"]["status"], "ok")
        self.assertEqual(widok["onchain_solana"]["slot"], SLOT)
        self.assertEqual(widok["onchain_co_ms"], 60_000)
        self.assertEqual(widok["swiece_co_ms"], 60_000)
        nazwy = [agent["nazwa"] for agent in widok["agenci"]]
        self.assertIn("On-chain Solana", nazwy)
        self.assertEqual(nazwy.count("On-chain Solana"), 1)
        self.assertIn("Strategy Researcher", nazwy)
        self.assertIn("Quant Candle", nazwy)
        self.assertIn("Sniper", nazwy)
        self.assertIn("Scout", nazwy)
        self.assertEqual(widok["limity"]["wyslano_on_chain"], "nie")
        self.assertEqual(widok["onchain_solana"]["wyslano_on_chain"], "nie")
        self.assertEqual(SWIEZOSC_S, 2.5)
        drugi = stanowisko.widok_onchain_solana(teraz=teraz)
        self.assertEqual(len(wywolania), 2)
        self.assertEqual(drugi["slot"], SLOT)

    def test_onchain_nie_zmienia_decyzji_snipera_ani_portfela(self):
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        stanowisko._state["monety"] = [{
            "bazowy": True,
            "nazwa": "SOL",
            "mint": SOL_MINT,
            "shield": stanowisko.ocen_shield({
                "bazowy": True,
                "sprawdzono_emisje": True,
                "mint_authority": None,
                "freeze_authority": None,
                "holders": [],
                "lp_locked_pct": None,
            }),
            "rynek": {},
            "wymiary": {},
        }]
        decyzja_przed = stanowisko._cykl_cen()
        self.assertIsNotNone(decyzja_przed)
        self.assertEqual(decyzja_przed["status"], "ZATWIERDZONA_NIEWYSLANA")
        karta_przed = dict(stanowisko._state["sniper"])
        portfel_przed = dict(stanowisko.widok_portfela({}))
        przed_http = stanowisko._liczniki["pobrania"]
        przed_jup = stanowisko._liczniki["jupiter_zapytania"]

        wywolania = []
        otwieracz, wywolania = self._klient(wywolania=wywolania)
        wynik = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, wymus=True, teraz=T0
        )
        self.assertEqual(wynik["status"], "ok")
        self.assertEqual(len(wywolania), 2)
        self.assertEqual(stanowisko._liczniki["pobrania"], przed_http)
        self.assertEqual(stanowisko._liczniki["jupiter_zapytania"], przed_jup)

        karta_po = dict(stanowisko._state["sniper"])
        self.assertEqual(karta_po["stan"], karta_przed["stan"])
        self.assertEqual(karta_po["powod"], karta_przed["powod"])
        self.assertEqual(
            (karta_po.get("decyzja") or {}).get("akcja"),
            (karta_przed.get("decyzja") or {}).get("akcja"),
        )
        portfel_po = dict(stanowisko.widok_portfela({}))
        self.assertEqual(portfel_po.get("gotowka_usd"), portfel_przed.get("gotowka_usd"))
        self.assertEqual(portfel_po.get("ilosc_sol"), portfel_przed.get("ilosc_sol"))
        self.assertEqual(portfel_po.get("wyslano_on_chain"), "nie")

        stanowisko._cooldown.clear()
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        decyzja_po = stanowisko._cykl_cen()
        self.assertIsNotNone(decyzja_po)
        self.assertEqual(decyzja_po["akcja"], decyzja_przed["akcja"])
        self.assertEqual(decyzja_po["status"], decyzja_przed["status"])
        self.assertEqual(len(wywolania), 2)

        kod_cyklu = inspect.getsource(stanowisko._cykl_cen)
        kod_sniper = inspect.getsource(stanowisko._ustaw_sniper)
        self.assertNotIn("pobierz_onchain_raz", kod_cyklu)
        self.assertNotIn("pobierz_onchain_raz", kod_sniper)
        self.assertIn("decyzja_luki", kod_cyklu)

    def test_kontekst_pul_z_pamieci_bez_http(self):
        def boom(*_a, **_k):
            raise AssertionError("nie wolno pobierać pul")
        zaufanie_ceny.odczyt = boom
        zaufanie_ceny._pamiec["wynik"] = {
            "pule": [{
                "adres_puli": zaufanie_ceny.PULA_SOL_USDC,
                "para": "SOL/USDC",
                "dex": "orca",
                "plynnosc_usd": 12_345.0,
                "czas_pobrania_utc": "2026-12-04T06:00:00+00:00",
                "etykieta": "Pula odniesienia",
                "blad": "",
            }],
            "atrybucja": "Data by Coingecko API",
        }
        stanowisko._state["monety"] = [{
            "bazowy": True,
            "nazwa": "SOL",
            "mint": SOL_MINT,
            "czas_utc": "2026-12-04T06:01:00+00:00",
            "rynek": {
                "para": "SOL/USDC",
                "dex": "orca",
                "plynnosc_usd": 9_000.0,
            },
        }]
        otwieracz, _wywolania = self._klient()
        widok = stanowisko.pobierz_onchain_raz(
            otwieracz=otwieracz, wymus=True, teraz=T0
        )
        wiersze = widok["kontekst_pul"]["wiersze"]
        rodzaje = [item["rodzaj"] for item in wiersze]
        self.assertIn("natywny_sol", rodzaje)
        self.assertIn("mint_wsol", rodzaje)
        self.assertIn("adres_puli", rodzaje)
        natywny = next(item for item in wiersze if item["rodzaj"] == "natywny_sol")
        wsol = next(item for item in wiersze if item["rodzaj"] == "mint_wsol")
        pula = next(
            item for item in wiersze
            if item["rodzaj"] == "adres_puli" and item.get("adres") == zaufanie_ceny.PULA_SOL_USDC
        )
        self.assertIsNone(natywny["adres"])
        self.assertEqual(wsol["adres"], SOL_MINT)
        self.assertNotEqual(pula["adres"], SOL_MINT)
        self.assertEqual(pula["para"], "SOL/USDC")
        self.assertAlmostEqual(pula["plynnosc_usd"], 12_345.0)
        self.assertEqual(pula["czas_danych_utc"], "2026-12-04T06:00:00+00:00")
        self.assertIn("pamięć podręczna", pula["zrodlo"])
        self.assertIsNone(pula["honeypot"])
        self.assertIsNone(pula["kontrola_holderow"])
        self.assertIsNone(pula["uprawnienia"])
        self.assertTrue(widok["kontekst_pul"]["nie_pobiera_pul"])
        self.assertTrue(widok["kontekst_pul"]["nie_pobiera_coingecko"])
        dex = next(
            item for item in wiersze
            if item["rodzaj"] == "adres_puli" and item.get("adres") is None
        )
        self.assertIn("nie ma adresu puli", dex["powod"])

    def test_wsol_nie_jest_emisja_natywnego_sol(self):
        tozsamosci = onchain_solana.kontekst_pul_sol(None)["tozsamosci"]
        self.assertTrue(tozsamosci["natywny_sol"]["nie_jest_mintem_wsol"])
        self.assertTrue(tozsamosci["mint_wsol"]["nie_jest_natywnym_sol"])
        self.assertIn(SOL_MINT, tozsamosci["mint_wsol"]["adres"])
        self.assertIsNone(tozsamosci["natywny_sol"]["adres"])
        self.assertNotIn("mint_authority", tozsamosci["natywny_sol"])
        self.assertNotIn("honeypot", tozsamosci["natywny_sol"])
        opis = tozsamosci["mint_wsol"]["opis"]
        self.assertIn("nie opisują emisji natywnego SOL", opis)

    def test_diagnostyka_nie_ujawnia_kluczy(self):
        sekret = "https://user:super-secret@rpc.example.com/path?api-key=SEKRET123"
        self.assertEqual(
            onchain_solana.adres_rpc_diagnostyka(sekret),
            "https://rpc.example.com",
        )
        ukryty = onchain_solana.ukryj_sekret("URLError: " + sekret)
        self.assertNotIn("super-secret", ukryty)
        self.assertNotIn("SEKRET123", ukryty)
        self.assertNotIn("user:", ukryty)
        widok = onchain_solana.zbuduj_widok(
            blad_cyklu="timeout https://key:abc@api.mainnet-beta.solana.com/?token=xyz",
            zrodlo_adres=sekret,
            czas_pobrania_unix=T0,
            teraz=T0,
        )
        self.assertNotIn("super-secret", json.dumps(widok))
        self.assertNotIn("SEKRET123", json.dumps(widok))
        self.assertNotIn("abc", widok["zrodlo_adres"])
        self.assertEqual(widok["zrodlo_adres"], "https://rpc.example.com")

    def test_panel_ma_karte_tabele_i_nie_zmienia_strategii(self):
        html = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn('id="onchain-solana-karta"', html)
        self.assertIn('id="onchain-siec"', html)
        self.assertIn('id="onchain-pule"', html)
        self.assertIn("function renderOnchainSolana", html)
        self.assertIn("natywne SOL", html)
        self.assertIn("mint WSOL", html)
        self.assertIn("adres puli", html)
        self.assertIn("DRY_RUN", html)
        self.assertIn("WYSLANO_ON_CHAIN=nie", html)
        self.assertIn("getSlot", html)
        self.assertIn("getBlockTime", html)
        kod = Path(stanowisko.__file__).read_text(encoding="utf-8") + html
        self.assertNotIn("send_transaction", kod)
        self.assertNotIn("sign_transaction", kod)
        self.assertIn('WYSLANO_ON_CHAIN = "nie"', Path(stanowisko.__file__).read_text(encoding="utf-8"))
        self.assertIn("pobierz_onchain_raz", inspect.getsource(stanowisko._petla_onchain))
        self.assertNotIn("pobierz_onchain_raz", inspect.getsource(stanowisko._cykl_cen))
        self.assertNotIn("pobierz_swiece_raz", inspect.getsource(stanowisko._petla_onchain))
        self.assertIn("On-chain Solana", stanowisko.AGENCI)
        self.assertEqual(SWIEZOSC_S, 2.5)
        zrodlo_petli = inspect.getsource(stanowisko.pobierz_onchain_raz)
        self.assertIn("_klient_rpc_onchain", zrodlo_petli)
        self.assertGreaterEqual(zrodlo_petli.count("with _lock:"), 2)
        self.assertIn("pobierz_onchain_raz", inspect.getsource(stanowisko._petla_onchain))


if __name__ == "__main__":
    unittest.main()
