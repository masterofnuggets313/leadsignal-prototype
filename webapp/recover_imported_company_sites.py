"""Recover only corporate site evidence, never populate companies.domain or site_url.

Dry run is read-only. An explicit matching plan fingerprint is required for apply.
The independent approved-site evidence is operator supplied, not inferred from upload.
Use approved_company_site ONLY in read-only corporate document projection.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from leadgen.importer import normalize_site_host, inn_valid

IMPORT_FACT = "imported_site_observation"
APPROVED_FACT = "reviewed_corporate_site"
APPROVED_SOURCE = "reviewed_official_company_site"
SOURCE_METHOD = "operator_exact_site_review"
APPROVED_BASIS = "exact_legal_inn_host_name"
MAX_REVIEW_AGE = 7


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _host(host):
    return (isinstance(host, str) and host == normalize_site_host(host)
            and bool(host))


def _inn(inn):
    return isinstance(inn, str) and len(inn) == 10 and inn_valid(inn) and len(set(inn)) > 1


def _name(name):
    return (isinstance(name, str) and 0 < len(name) <= 500 and name == name.strip()
            and not any(ord(ch) < 32 for ch in name))


def _url(value, host):
    if (not isinstance(value, str) or not 1 <= len(value) <= 500
            or not value.isascii() or any(ord(c) < 33 or ord(c) > 126 or c in "\\%" for c in value)):
        return False
    try:
        p = urlsplit(value)
        return (p.scheme == "https" and p.netloc == host and p.hostname == host
                and not p.query and not p.fragment
                and bool(re.fullmatch(r"/[A-Za-z0-9_./~-]*", p.path))
                and "//" not in p.path and not any(x in (".", "..") for x in p.path.split("/")))
    except ValueError:
        return False


def _fresh(value, today):
    try:
        d = date.fromisoformat(value)
        return value == d.isoformat() and 0 <= (today - d).days <= MAX_REVIEW_AGE
    except (ValueError, TypeError):
        return False


def _row(conn, cid, owner, run_id=None):
    if type(cid) is not int or cid <= 0 or not isinstance(owner, str) or not owner:
        return None
    cols = ("c.id,c.inn,c.legal_name,c.domain,c.site_url,c.entity_confirmed,c.run_id,r.status")
    q = ("SELECT " + cols + " FROM companies c JOIN runs r ON r.id=c.run_id "
         "WHERE c.id=? AND r.owner COLLATE BINARY=?")
    params = [cid, owner]
    if run_id is not None:
        q += " AND r.id=?"
        params.append(run_id)
    row = conn.execute(q, params).fetchone()
    return tuple(row) if row else None


def _observations(conn, cid, fact):
    return [tuple(x) for x in conn.execute(
        """SELECT source_name, source_type, url, quote, context, method, match_basis,
                  reliability, extra FROM evidences
           WHERE entity_type='company' AND entity_id=? AND fact=? ORDER BY id""", (cid, fact))]


def _approval_context(inn, name, checked_on):
    return _json({"inn": inn, "legal_name": name, "reviewed_on": checked_on})


def approved_company_site(conn, company_id, owner, inn, legal_name, *, today=None):
    """Provide an exact reviewed host, no request-time network or writes.

    A conflicting or changed owner/entity/host, stale review, or absent review
    returns an empty string, even if an uploaded candidate exists.
    """
    row = _row(conn, company_id, owner)
    if not row or row[1] != inn or row[2] != legal_name or row[5] != 1 or row[7] != "done":
        return ""
    if not _inn(inn) or not _name(legal_name):
        return ""
    obs = _observations(conn, company_id, APPROVED_FACT)
    if len(obs) != 1:
        return ""
    src, typ, url, host, context, method, basis, reliability, _ = obs[0]
    if (src, typ, method, basis, reliability) != (
            APPROVED_SOURCE, "site_review", SOURCE_METHOD, APPROVED_BASIS, "confirmed"):
        return ""
    try:
        obj = json.loads(context)
        checked = obj["reviewed_on"]
        if obj != {"inn": inn, "legal_name": legal_name, "reviewed_on": checked}:
            return ""
    except (TypeError, ValueError, KeyError):
        return ""
    if not _host(host) or not _url(url, host) or not _fresh(checked, today or date.today()):
        return ""
    if row[3] and row[3] != host:
        return ""
    if row[4] and normalize_site_host(row[4]) != host:
        return ""
    candidates = _observations(conn, company_id, IMPORT_FACT)
    if not candidates or any(x[3] != host for x in candidates):
        return ""
    return host


def make_plan(conn, owner, run_id, candidates, approvals, source_sha256, *, today=None):
    today = today or date.today()
    if type(run_id) is not int or run_id <= 0 or not isinstance(owner, str) or not owner:
        raise ValueError("invalid scope")
    if not isinstance(source_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", source_sha256):
        raise ValueError("invalid input hash")
    run = conn.execute(
        "SELECT status FROM runs WHERE id=? AND owner COLLATE BINARY=?", (run_id, owner)).fetchone()
    if not run or run[0] != "done":
        raise ValueError("owner/run mismatch or run not completed")
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 1000 or not isinstance(approvals, list):
        raise ValueError("invalid manifest")
    ids = set()
    inns = set()
    mapped = {}
    pending = []
    counts = {"candidates": len(candidates), "approvals": len(approvals),
              "candidate_insert": 0, "candidate_existing": 0, "approval_insert": 0, "approval_existing": 0}
    for item in candidates:
        if not isinstance(item, dict) or set(item) != {"id", "inn", "legal_name", "domain", "entity_confirmed", "candidate_host"}:
            raise ValueError("invalid candidate shape")
        cid, inn, name, host = item["id"], item["inn"], item["legal_name"], item["candidate_host"]
        if (type(cid) is not int or cid <= 0 or not _inn(inn) or not _name(name) or not _host(host)
                or item["domain"] not in ("", None) or type(item["entity_confirmed"]) is not int or item["entity_confirmed"] != 1
                or cid in ids or inn in inns):
            raise ValueError("invalid or duplicate candidate")
        row = _row(conn, cid, owner, run_id)
        if not row or row[1] != inn or row[2] != name or row[3] or row[4] or row[5] != 1 or row[7] != "done":
            raise ValueError("card identity or state mismatch")
        if conn.execute("SELECT COUNT(*) FROM companies WHERE run_id=? AND inn=?", (run_id, inn)).fetchone()[0] != 1:
            raise ValueError("ambiguous company in run")
        ids.add(cid)
        inns.add(inn)
        mapped[cid] = item
        existing = _observations(conn, cid, IMPORT_FACT)
        if existing:
            if any((x[0], x[1], x[3], x[7]) != ("uploaded_company_list", "import", host, "reported_unverified")
                   for x in existing):
                raise ValueError("existing site evidence conflicts")
            counts["candidate_existing"] += 1
        else:
            pending.append((cid, IMPORT_FACT, "uploaded_company_list", "import", "", host, "Ссылка на сайт",
                            "import_recovery_exact_inn", "company_row", "reported_unverified",
                            _json({"source_sha256": source_sha256, "run_id": run_id})))
            counts["candidate_insert"] += 1
    approved_ids = set()
    for item in approvals:
        if not isinstance(item, dict) or set(item) != {"id", "inn", "legal_name", "candidate_host", "identity_url", "reviewed_on"}:
            raise ValueError("invalid approval shape")
        cid = item["id"]
        candidate = mapped.get(cid)
        if not candidate or cid in approved_ids or any(candidate[k] != item[k] for k in ("inn", "legal_name", "candidate_host")):
            raise ValueError("unscoped or mismatched approval")
        approved_ids.add(cid)
        host = item["candidate_host"]
        url, checked = item["identity_url"], item["reviewed_on"]
        if not _url(url, host) or not _fresh(checked, today):
            raise ValueError("invalid or stale identity review")
        context = _approval_context(item["inn"], item["legal_name"], checked)
        proposed = (APPROVED_SOURCE, "site_review", url, host, context, SOURCE_METHOD,
                    APPROVED_BASIS, "confirmed", "")
        existing = _observations(conn, cid, APPROVED_FACT)
        if existing:
            if existing != [proposed]:
                raise ValueError("existing official-site review conflicts")
            counts["approval_existing"] += 1
        else:
            pending.append((cid, APPROVED_FACT, *proposed))
            counts["approval_insert"] += 1
    pending.sort()
    plan_sha = hashlib.sha256(_json({"owner": owner, "run_id": run_id, "source_sha256": source_sha256,
                                     "candidates": sorted(candidates, key=lambda x: x["id"]),
                                     "approvals": sorted(approvals, key=lambda x: x["id"]),
                                     "counts": counts, "pending": pending}).encode("utf-8")).hexdigest()
    return pending, counts, plan_sha


def apply_plan(conn, pending):
    conn.executemany(
        """INSERT INTO evidences (entity_type,entity_id,fact,source_name,source_type,url,quote,context,
                method,match_basis,reliability,extra,received_at)
           VALUES ('company',?,?,?,?,?,?,?,?,?,?,?,datetime('now'))""", pending)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", required=True, type=Path)
    p.add_argument("--owner", required=True)
    p.add_argument("--run-id", required=True, type=int)
    p.add_argument("--candidates", required=True, type=Path)
    p.add_argument("--approvals", type=Path)
    p.add_argument("--source-sha256", required=True)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--expect-plan-sha256")
    a = p.parse_args(argv)
    if a.apply != bool(a.expect_plan_sha256):
        p.error("--apply requires --expect-plan-sha256, and vice versa")
    try:
        candidates = json.loads(a.candidates.read_text(encoding="utf-8"))
        approvals = json.loads(a.approvals.read_text(encoding="utf-8")) if a.approvals else []
        uri = a.db.resolve(strict=True).as_uri() + ("?mode=rw" if a.apply else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE" if a.apply else "BEGIN")
            pending, counts, digest = make_plan(conn,a.owner,a.run_id,candidates,approvals,a.source_sha256)
            if a.apply:
                if digest != a.expect_plan_sha256:
                    raise ValueError("plan changed; no writes")
                apply_plan(conn, pending)
            print(_json({"mode": "applied" if a.apply else "dry_run", **counts, "plan_sha256": digest}))
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        # Never echo records or untrusted strings.
        print("recovery rejected: " + type(exc).__name__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
