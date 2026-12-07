#!/usr/bin/env python3
"""Download the OpenERP 6.1 filestore of SC Forniture Ospedaliere over XML-RPC (read only).

The production dump has no filestore: every ir_attachment row has db_datas NULL and a store_fname.
This script reads `datas` of each attachment and writes it to DEST/<store_fname>, the same layout as
the 6.1 filestore, so the ETL can read files by store_fname.

- ids come from --local-db: the 6.1 db restored from the dump taken at the stop, so the files born after the first
  download are fetched too;
- resumable: a file already on disk with the expected size is skipped;
- the production certificate is expired: TLS verification is off for this host only.

Usage:
    python3 -I fetch_filestore.py --env ~/.claude/secrets/fornitureospedaliere61.env \
        --local-db fornitureospedaliere61 --dest ~/fornitureospedaliere_filestore --workers 3
"""

import argparse
import base64
import os
import ssl
import subprocess
import sys
import threading
import time
import xmlrpc.client
from concurrent.futures import ThreadPoolExecutor, as_completed


def load_env(path):
    env = {}
    with open(os.path.expanduser(path)) as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    return env


def local_attachments(local_db):
    sql = (
        "select id, store_fname, coalesce(file_size, 0) from ir_attachment "
        "where store_fname is not null and db_datas is null order by id"
    )
    out = subprocess.run(
        ["psql", "-d", local_db, "-AtF", "\t", "-c", sql],
        check=True, capture_output=True, text=True,
    ).stdout
    rows = []
    for line in out.splitlines():
        att_id, fname, size = line.split("\t")
        rows.append((int(att_id), fname, int(size)))
    return rows


class Remote:
    _local = threading.local()

    def __init__(self, env):
        self.url = env["FO61_URL"].rstrip("/")
        self.db = env["FO61_DB"]
        self.pw = env["FO61_PASSWORD"]
        self.ctx = ssl._create_unverified_context()  # expired certificate on this host
        common = xmlrpc.client.ServerProxy(self.url + "/xmlrpc/common", context=self.ctx)
        self.uid = common.login(self.db, env["FO61_USER"], self.pw)
        if not self.uid:
            sys.exit("login failed")

    def proxy(self):
        # one ServerProxy per thread: xmlrpc.client connections are not thread safe
        if not getattr(self._local, "proxy", None):
            self._local.proxy = xmlrpc.client.ServerProxy(
                self.url + "/xmlrpc/object", context=self.ctx, allow_none=True
            )
        return self._local.proxy

    def call(self, model, method, *args):
        return self.proxy().execute(self.db, self.uid, self.pw, model, method, *args)


def fetch_one(remote, dest, att_id, store_fname, expected, retries=3):
    path = os.path.join(dest, store_fname)
    if os.path.exists(path) and (not expected or os.path.getsize(path) == expected):
        return "skip", 0
    for attempt in range(1, retries + 1):
        try:
            rec = remote.call("ir.attachment", "read", [att_id], ["datas"])
            data = base64.b64decode(rec[0]["datas"] or b"") if rec else b""
            break
        except Exception as exc:  # network hiccups on a long run
            if attempt == retries:
                return f"error {type(exc).__name__}: {str(exc)[:120]}", 0
            time.sleep(5 * attempt)
    if not rec:
        return "missing", 0
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    if expected and len(data) != expected:
        return f"size {len(data)}!={expected}", len(data)
    return "ok", len(data)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True)
    ap.add_argument("--local-db", required=True)
    ap.add_argument("--dest", required=True)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    dest = os.path.expanduser(args.dest)
    os.makedirs(dest, exist_ok=True)
    remote = Remote(load_env(args.env))
    rows = local_attachments(args.local_db)
    if args.limit:
        rows = rows[: args.limit]
    total = len(rows)
    print(f"{total} attachments to check, dest {dest}", flush=True)

    log_path = os.path.join(dest, "_fetch_errors.tsv")
    counts, done_bytes, start = {}, 0, time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool, open(log_path, "a") as log:
        futures = {pool.submit(fetch_one, remote, dest, *row): row for row in rows}
        for n, fut in enumerate(as_completed(futures), 1):
            status, size = fut.result()
            key = status.split()[0]
            counts[key] = counts.get(key, 0) + 1
            done_bytes += size
            if key not in ("ok", "skip"):
                att_id, fname, expected = futures[fut]
                log.write(f"{att_id}\t{fname}\t{expected}\t{status}\n")
                log.flush()
            if n % 500 == 0 or n == total:
                elapsed = time.time() - start
                print(
                    f"{n}/{total} {counts} {done_bytes / 1e9:.2f} GB "
                    f"{elapsed / 60:.1f} min",
                    flush=True,
                )
    print("done", counts, flush=True)


if __name__ == "__main__":
    main()
