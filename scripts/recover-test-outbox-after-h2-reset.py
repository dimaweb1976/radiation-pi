"""Recover only 404-blocked test messages after reseeding the H2 test server."""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def main() -> None:
    path = Path(__file__).resolve().parents[1] / "data/pi-lan/outbox.sqlite3"
    if not path.is_file():
        raise SystemExit(f"Outbox does not exist: {path}")
    backup = path.with_name("outbox-before-h2-recovery-" +
                            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".sqlite3")
    with sqlite3.connect(path) as connection:
        invalid = connection.execute(
            "SELECT state,last_status,count(*) FROM messages "
            "WHERE state = 'blocked' AND last_status IS NOT 404 "
            "GROUP BY state,last_status"
        ).fetchall()
        if invalid:
            raise SystemExit(f"Other blocked errors require manual review: {invalid}")
        with sqlite3.connect(backup) as target:
            connection.backup(target)
        with connection:
            recovered = connection.execute(
                "UPDATE messages SET state = 'pending', last_status = NULL, next_attempt_at = 0 "
                "WHERE state = 'blocked' AND last_status = 404"
            ).rowcount
            connection.execute("UPDATE messages SET next_attempt_at = 0 WHERE state = 'pending'")
        pending = connection.execute(
            "SELECT count(*) FROM messages WHERE state = 'pending'"
        ).fetchone()[0]
    print(f"Backup: {backup}")
    print(f"Recovered 404-blocked: {recovered}; pending for replay: {pending}")


if __name__ == "__main__":
    main()
