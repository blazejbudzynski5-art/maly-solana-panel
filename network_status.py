
import socket
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

HOST = "api.dexscreener.com"
URL = "https://api.dexscreener.com/latest/dex/search?q=SOL"


def get_network_status():
    result = {
        "internet": "BRAK",
        "dns": "BRAK",
        "api": "BRAK",
        "http": None,
        "czas_ms": None,
        "blad": "",
    }

    try:
        socket.getaddrinfo(HOST, 443)
        result["dns"] = "OK"
    except OSError as error:
        result["blad"] = f"DNS: {type(error).__name__}"
        return result

    start = time.monotonic()

    try:
        request = Request(URL, headers={"User-Agent": "MalyPanel/1.0"})
        with urlopen(request, timeout=5) as response:
            result["http"] = response.status
            result["czas_ms"] = round(
                (time.monotonic() - start) * 1000
            )
            result["internet"] = "OK"
            result["api"] = "OK" if response.status == 200 else "BLAD"
    except HTTPError as error:
        result["internet"] = "OK"
        result["http"] = error.code
        result["api"] = "BLAD"
        result["blad"] = f"HTTP {error.code}"
    except (URLError, TimeoutError, OSError) as error:
        result["blad"] = type(error).__name__

    return result


if __name__ == "__main__":
    print(get_network_status())

