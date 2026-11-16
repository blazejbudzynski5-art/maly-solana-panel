
import ast
import re
import subprocess
from datetime import datetime, timezone

SERVICE = "solana-telegram.service"

def get_telegram_status():
    result = {
        "ostatni_przebieg": None,
        "wiersze": 0,
        "wyslane": 0,
        "pominiete": 0,
        "zbiorcze": 0,
        "bledy": 0,
        "ostatnie_ostrzezenie": None,
        "status": "brak danych",
    }

    try:
        proc = subprocess.run(
            [
                "journalctl",
                "--user",
                "-u", SERVICE,
                "--since", "24 hours ago",
                "-n", "500",
                "--no-pager",
                "-o", "cat",
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )

        if proc.returncode != 0:
            result["status"] = "blad odczytu logow"
            return result

        lines = proc.stdout.splitlines()

        for line in lines:
            if "WARNING" in line:
                # Nie udostępniamy pełnej treści logów.
                # Pokazujemy wyłącznie rodzaj ostrzeżenia.
                if "ReadTimeout" in line:
                    result["ostatnie_ostrzezenie"] = "Telegram API: ReadTimeout"
                elif "ConnectTimeout" in line:
                    result["ostatnie_ostrzezenie"] = "Telegram API: ConnectTimeout"
                else:
                    result["ostatnie_ostrzezenie"] = "Inne ostrzeżenie"

            if "Przebieg:" not in line:
                continue

            match = re.search(r"Przebieg:\s*(\{.*\})", line)
            if not match:
                continue

            try:
                stats = ast.literal_eval(match.group(1))
                if not isinstance(stats, dict):
                    continue

                for key in (
                    "wiersze", "wyslane", "pominiete",
                    "zbiorcze", "bledy"
                ):
                    result[key] = int(stats.get(key, 0))

                timestamp = re.search(
                    r"(\d{4}-\d{2}-\d{2} "
                    r"\d{2}:\d{2}:\d{2}) UTC",
                    line,
                )
                if timestamp:
                    result["ostatni_przebieg"] = (
                        timestamp.group(1) + " UTC"
                    )

                result["status"] = "OK"

            except (ValueError, SyntaxError, TypeError):
                continue

    except (OSError, subprocess.TimeoutExpired):
        result["status"] = "blad odczytu logow"

    return result


if __name__ == "__main__":
    import json
    print(json.dumps(
        get_telegram_status(),
        ensure_ascii=False,
        indent=2
    ))

