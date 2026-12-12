import json
import math
import os
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import app
import stanowisko
from zdrowie import ZRODLA, widok_zdrowia


SEKR_ENV = "cgk-TEST-9f3a7c1e-TOKEN"
SEKR_PLIK = "plik-TOKEN-zz998877"
SEKR_CZAT = "chat-99887766"
SEKR_INTERWAL = "interwal-SEKRET-123456"


def _cena(teraz, wiek, blad="", nieudane=False, cena=100.0):
    return {
        "cena": cena,
        "pobrano": teraz - wiek,
        "blad": blad,
        "nieudane": nieudane,
        "host": SEKR_ENV,
    }


class TestHealth(unittest.TestCase):
    KLUCZE = (
        "PANEL_HISTORIA",
        "PANEL_TELEGRAM_ENV",
        "COINGECKO_API_KEY",
        "COINGECKO_DEMO",
        "COINGECKO_INTERWAL_S",
        "COINGECKO_REFERENCYJNA",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
    )

    def setUp(self):
        self._env = {nazwa: os.environ.get(nazwa) for nazwa in self.KLUCZE}
        for nazwa in self.KLUCZE:
            os.environ.pop(nazwa, None)
        self._cache = {nazwa: stanowisko._cache.get(nazwa) for nazwa in ZRODLA}
        self._httpd = None
        self._watek = None

    def tearDown(self):
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        if self._watek is not None:
            self._watek.join(timeout=2)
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

    def _ustaw(self, teraz, wiek):
        for nazwa in ZRODLA:
            stanowisko._cache[nazwa] = _cena(teraz, wiek)

    def _wiersz(self, dane, nazwa):
        for wiersz in dane["zrodla"]:
            if wiersz["nazwa"] == nazwa:
                return wiersz
        self.fail(nazwa)

    def test_swiezosc_czterech_zrodel_i_interwal_coingecko(self):
        teraz = 20_000.0
        self._ustaw(teraz, 2.0)
        dane = widok_zdrowia(12.5, teraz=teraz)
        self.assertEqual(set(dane), {"czas_dzialania_s", "zrodla"})
        self.assertEqual([wiersz["nazwa"] for wiersz in dane["zrodla"]], list(ZRODLA))
        self.assertEqual(dane["czas_dzialania_s"], 12.5)
        for nazwa in ("Jupiter", "Binance", "OKX", "Kraken"):
            wiersz = self._wiersz(dane, nazwa)
            self.assertEqual(wiersz["prog_s"], 2.5)
            self.assertTrue(wiersz["swieze"])
            self.assertAlmostEqual(wiersz["wiek_s"], 2.0)
            self.assertEqual(wiersz["ostatni_blad"], "")
        cg = self._wiersz(dane, "CoinGecko")
        self.assertEqual(cg["prog_s"], 1.5)
        self.assertFalse(cg["swieze"])
        self.assertAlmostEqual(cg["wiek_s"], 2.0)

        self._ustaw(teraz, 1.5)
        na_progu = widok_zdrowia(1, teraz=teraz)
        self.assertTrue(self._wiersz(na_progu, "CoinGecko")["swieze"])
        self._ustaw(teraz, 1.6)
        za_progiem = widok_zdrowia(1, teraz=teraz)
        self.assertFalse(self._wiersz(za_progiem, "CoinGecko")["swieze"])
        self.assertTrue(self._wiersz(za_progiem, "Jupiter")["swieze"])

        stanowisko._cache["Jupiter"] = _cena(teraz, 2.5)
        self.assertTrue(self._wiersz(widok_zdrowia(1, teraz=teraz), "Jupiter")["swieze"])
        stanowisko._cache["Jupiter"] = _cena(teraz, 2.501)
        stary = self._wiersz(widok_zdrowia(1, teraz=teraz), "Jupiter")
        self.assertFalse(stary["swieze"])
        self.assertAlmostEqual(stary["wiek_s"], 2.501)
        self.assertEqual(stanowisko.SWIEZOSC_S, 2.5)

    def test_demo_coingecko_liczy_wlasny_interwal(self):
        os.environ["COINGECKO_DEMO"] = "1"
        teraz = 30_000.0
        self._ustaw(teraz, 10.0)
        dane = widok_zdrowia(3, teraz=teraz)
        cg = self._wiersz(dane, "CoinGecko")
        self.assertEqual(cg["prog_s"], 600.0)
        self.assertTrue(cg["swieze"])
        self.assertAlmostEqual(cg["wiek_s"], 10.0)
        for nazwa in ("Jupiter", "Binance", "OKX", "Kraken"):
            wiersz = self._wiersz(dane, nazwa)
            self.assertEqual(wiersz["prog_s"], 2.5)
            self.assertFalse(wiersz["swieze"])
            self.assertAlmostEqual(wiersz["wiek_s"], 10.0)
        self._ustaw(teraz, 600.0)
        self.assertTrue(self._wiersz(widok_zdrowia(1, teraz=teraz), "CoinGecko")["swieze"])
        self._ustaw(teraz, 600.1)
        self.assertFalse(self._wiersz(widok_zdrowia(1, teraz=teraz), "CoinGecko")["swieze"])

    def test_blad_i_brak_ceny_nie_sa_swieze(self):
        teraz = 40_000.0
        self._ustaw(teraz, 0.1)
        stanowisko._cache["OKX"] = _cena(teraz, 0.1, blad="HTTP 500 " + ("x" * 200), nieudane=True)
        stanowisko._cache.pop("Kraken", None)
        dane = widok_zdrowia(1, teraz=teraz)
        okx = self._wiersz(dane, "OKX")
        self.assertFalse(okx["swieze"])
        self.assertAlmostEqual(okx["wiek_s"], 0.1)
        self.assertLessEqual(len(okx["ostatni_blad"]), 160)
        self.assertTrue(okx["ostatni_blad"].startswith("HTTP 500"))
        kraken = self._wiersz(dane, "Kraken")
        self.assertFalse(kraken["swieze"])
        self.assertIsNone(kraken["wiek_s"])
        self.assertEqual(kraken["ostatni_blad"], "brak danych")
        self.assertEqual(kraken["prog_s"], 2.5)

    def test_health_nie_ujawnia_sekretow(self):
        teraz = 50_000.0
        os.environ["COINGECKO_API_KEY"] = SEKR_ENV
        os.environ["COINGECKO_INTERWAL_S"] = SEKR_INTERWAL
        os.environ["TELEGRAM_BOT_TOKEN"] = "tg-TOKEN-abc12345"
        os.environ["TELEGRAM_CHAT_ID"] = SEKR_CZAT
        katalog = Path(os.environ.get("TMPDIR", "/tmp")) / "maly-health-sekret"
        katalog.mkdir(parents=True, exist_ok=True)
        env_plik = katalog / "telegram.env"
        env_plik.write_text(
            f"TELEGRAM_BOT_TOKEN={SEKR_PLIK}\nTELEGRAM_CHAT_ID={SEKR_CZAT}\n",
            encoding="utf-8",
        )
        os.environ["PANEL_TELEGRAM_ENV"] = str(env_plik)
        self._ustaw(teraz, 0.2)
        stanowisko._cache["Binance"] = _cena(
            teraz,
            0.2,
            blad=f"auth {SEKR_ENV} {SEKR_PLIK} {SEKR_CZAT} tg-TOKEN-abc12345",
            nieudane=True,
        )
        stanowisko._cache["Binance"]["url"] = "https://binance.example/?key=" + SEKR_ENV
        tekst = json.dumps(widok_zdrowia(4, teraz=teraz), ensure_ascii=False)
        for sekret in (SEKR_ENV, SEKR_PLIK, SEKR_CZAT, SEKR_INTERWAL, "tg-TOKEN-abc12345"):
            self.assertNotIn(sekret, tekst)
        self.assertNotIn("COINGECKO_API_KEY", tekst)
        self.assertNotIn("TELEGRAM_BOT_TOKEN", tekst)
        self.assertNotIn("PANEL_TELEGRAM_ENV", tekst)
        self.assertIn("[redacted]", tekst)
        binance = self._wiersz(json.loads(tekst), "Binance")
        self.assertFalse(binance["swieze"])
        cg = self._wiersz(json.loads(tekst), "CoinGecko")
        self.assertIsNone(cg["prog_s"])
        self.assertFalse(cg["swieze"])

    def _serwer(self):
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self._watek = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._watek.start()
        return self._httpd.server_address[1]

    def test_trasa_health_bez_sekretu(self):
        os.environ["COINGECKO_API_KEY"] = SEKR_ENV
        os.environ["TELEGRAM_BOT_TOKEN"] = "tg-TOKEN-abc12345"
        teraz_mono = time.monotonic()
        stanowisko._cache["Jupiter"] = _cena(teraz_mono, 0.05, blad=SEKR_ENV, nieudane=True)
        for nazwa in ("Binance", "OKX", "Kraken", "CoinGecko"):
            stanowisko._cache[nazwa] = _cena(teraz_mono, 0.05)
        port = self._serwer()
        with urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as odpowiedz:
            self.assertEqual(odpowiedz.status, 200)
            self.assertIn("application/json", odpowiedz.headers.get("Content-Type", ""))
            dane = json.loads(odpowiedz.read().decode("utf-8"))
        self.assertGreaterEqual(dane["czas_dzialania_s"], 0)
        self.assertTrue(math.isfinite(dane["czas_dzialania_s"]))
        self.assertEqual([wiersz["nazwa"] for wiersz in dane["zrodla"]], list(ZRODLA))
        jupiter = self._wiersz(dane, "Jupiter")
        self.assertFalse(jupiter["swieze"])
        self.assertNotIn(SEKR_ENV, json.dumps(dane))
        self.assertNotIn("tg-TOKEN-abc12345", json.dumps(dane))
        self.assertIn("[redacted]", jupiter["ostatni_blad"])
        with urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as drugi:
            pozniej = json.loads(drugi.read().decode("utf-8"))
        self.assertGreaterEqual(pozniej["czas_dzialania_s"], dane["czas_dzialania_s"])
        try:
            urlopen(f"http://127.0.0.1:{port}/health-inne", timeout=3)
        except HTTPError as error:
            self.assertEqual(error.code, 404)
        else:
            self.fail("oczekiwano 404")
        html = Path(app.__file__).read_text(encoding="utf-8")
        self.assertIn("DRY_RUN", html)
        self.assertIn("zablokuj_wyplate", html)

    def test_adres_nasluchu_lokalny_i_port(self):
        klucze = ("PORT", "PANEL_HOST", "PANEL_PORT")
        saved = {nazwa: os.environ.get(nazwa) for nazwa in klucze}
        try:
            for nazwa in klucze:
                os.environ.pop(nazwa, None)
            self.assertEqual(app.adres_nasluchu(), ("127.0.0.1", 8766))
            os.environ["PANEL_PORT"] = "9001"
            self.assertEqual(app.adres_nasluchu(), ("127.0.0.1", 9001))
            os.environ["PORT"] = "10000"
            self.assertEqual(app.adres_nasluchu(), ("0.0.0.0", 10000))
            os.environ["PANEL_HOST"] = "127.0.0.1"
            self.assertEqual(app.adres_nasluchu(), ("127.0.0.1", 10000))
            os.environ["PORT"] = "0"
            with self.assertRaises(ValueError):
                app.adres_nasluchu()
        finally:
            for nazwa, wartosc in saved.items():
                if wartosc is None:
                    os.environ.pop(nazwa, None)
                else:
                    os.environ[nazwa] = wartosc

    def test_post_zlecenia_wylaczony_domyslnie(self):
        from urllib.request import Request

        poprzedni = os.environ.get("PANEL_TRADING_EXECUTION")
        os.environ.pop("PANEL_TRADING_EXECUTION", None)
        port = self._serwer()
        try:
            self.assertFalse(stanowisko.wykonanie_dozwolone())
            for sciezka in ("/api/zlecenie-probne", "/api/wyplata"):
                req = Request(
                    f"http://127.0.0.1:{port}{sciezka}",
                    data=b'{"akcja":"KUP","udzial":0.05}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    urlopen(req, timeout=3)
                except HTTPError as error:
                    self.assertEqual(error.code, 403)
                    body = json.loads(error.read().decode("utf-8"))
                else:
                    self.fail("oczekiwano 403")
                self.assertEqual(body["status"], "ODCZYT")
                self.assertEqual(body["wyslano_on_chain"], "nie")
                self.assertEqual(body["wyplaty"], "ZAKAZANE")
                self.assertNotIn("COINGECKO", json.dumps(body))
        finally:
            if poprzedni is None:
                os.environ.pop("PANEL_TRADING_EXECUTION", None)
            else:
                os.environ["PANEL_TRADING_EXECUTION"] = poprzedni


if __name__ == "__main__":
    unittest.main()
