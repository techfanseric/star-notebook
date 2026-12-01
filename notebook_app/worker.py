"""Refresh configured profiles once per hour while the compose service is running."""

import os
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from . import digest, stars
from .local import DATA, Client, database, exclusive, save_private


def profile_token(folder):
    file = folder / "github.token"
    return file.read_text().strip() if file.is_file() else None


def run_once(folder):
    from .publication import publish

    failures = []
    with exclusive(folder), closing(database(folder)) as db:
        client = Client(folder)
        token = profile_token(folder)
        for account, needs_token in db.execute(
            "SELECT account,needs_token FROM scheduled ORDER BY account"
        ).fetchall():
            try:
                if needs_token and not token:
                    raise ValueError("请用 set-token 重新授权该账号。")
                stars.sync(db, client, account, token if needs_token else None)
            except Exception as error:
                failures.append(f"Stars {account}: {error}")
        try:
            digest.refresh(db, token=token)
        except Exception as error:
            failures.append(f"GitHub: {error}")
        try:
            publish(db, client)
        except Exception as error:
            failures.append(f"Karakeep: {error}")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        save_private(
            folder / "last-refresh.json",
            {"at": now, "ok": not failures, "errors": failures},
        )
    return failures


def main():
    os.umask(0o077)
    while True:
        for keys in sorted(DATA.glob("*/keys.json")):
            try:
                failures = run_once(keys.parent)
                if failures:
                    print(
                        f"{keys.parent.name}: " + " | ".join(failures),
                        file=sys.stderr,
                        flush=True,
                    )
            except Exception as err:
                print(f"{keys.parent.name}: {err}", file=sys.stderr, flush=True)
        time.sleep(3600)


if __name__ == "__main__":
    main()
