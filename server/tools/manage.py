"""Administration from the server shell: first admin, invite links, PC tokens.

    python -m tools.manage create-admin --login ramzan --name "Рамзан"
    python -m tools.manage invite --login ramzan
    python -m tools.manage worker --name home-pc
    python -m tools.manage backup
    python -m tools.manage test-synth --login ramzan --voice-id 1 --text "Проверка связи."   # for end-to-end checks

Reads the same environment as the service (STUDIO_DATA_DIR, STUDIO_BASE_URL).
"""

from __future__ import annotations

import argparse
import sys

from studio.config import load_settings
from studio.core import Studio
from studio.db import Database, init_db, now
from studio.routes_auth import LOGIN_RE, make_invite
from studio.security import new_token, token_hash


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="manage")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("create-admin")
    a.add_argument("--login", required=True)
    a.add_argument("--name", required=True)
    i = sub.add_parser("invite")
    i.add_argument("--login", required=True)
    w = sub.add_parser("worker")
    w.add_argument("--name", required=True)
    sub.add_parser("backup")
    t = sub.add_parser("test-synth")
    t.add_argument("--login", required=True)
    t.add_argument("--voice-id", type=int, required=True)
    t.add_argument("--text", required=True)
    t.add_argument("--mood", default=None)
    t.add_argument("--preview", action="store_true")
    args = ap.parse_args(argv)

    settings = load_settings()
    init_db(settings.db_path)
    db = Database(settings.db_path)

    if args.cmd == "create-admin":
        if not LOGIN_RE.match(args.login):
            print("login: 2–40 latin letters, digits, . _ -", file=sys.stderr)
            return 2
        if db.one("select 1 from users where login=?", (args.login,)):
            print("user exists; use `invite` for a new link", file=sys.stderr)
            return 1
        uid = db.run("insert into users(login,display_name,role,created_at) values(?,?, 'admin', ?)", (args.login, args.name, now()))
        print(make_invite(db, settings.base_url, uid)["url"])
    elif args.cmd == "invite":
        u = db.one("select id from users where login=?", (args.login,))
        if u is None:
            print("no such user", file=sys.stderr)
            return 1
        print(make_invite(db, settings.base_url, u["id"])["url"])
    elif args.cmd == "worker":
        token = new_token(32)
        existing = db.one("select id from workers where name=?", (args.name,))
        if existing:
            db.run("update workers set token_hash=?, revoked=0 where id=?", (token_hash(token), existing["id"]))
        else:
            db.run("insert into workers(name,token_hash,created_at) values(?,?,?)", (args.name, token_hash(token), now()))
        print(token)
    elif args.cmd == "backup":
        print(Studio(settings, db).backup())
    elif args.cmd == "test-synth":
        u = db.one("select * from users where login=?", (args.login,))
        if u is None:
            print("no such user", file=sys.stderr)
            return 1
        # The running service wakes waiting workers on its own; a worker that is not long-polling picks it up on the next lease.
        rid = Studio(settings, db).create_request(u, "preview" if args.preview else "quick", args.text, args.voice_id, args.mood, {})
        print(f"request {rid} queued; see it in the studio history of {args.login}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
