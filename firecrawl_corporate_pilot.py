"""Explicit finite corporate-site Firecrawl pilot (no role/contact lookup or page fetch).

The only possible external POST is one basic /v2/search per reserved corporate entity.
Output is a candidate-only manifest accepted by company_site_discovery.plan/apply.
No actual database writes, only the private attempt journal and new output artifact.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit

from leadgen import corporate_identity as identity
from leadgen import public_company_pdf as guard
from leadgen import sitesearch
from leadgen import regions
from webapp import company_site_discovery as discovery
from webapp import company_api_fns_observations as api_fns

BASE = "https://api.firecrawl.dev/v2"
LIMIT = 10
CREDITS = 2
FREE_PLAN_CREDITS = 1000
MAX_RESPONSE = 1_000_000
STOP_STATES = {"source_restricted", "source_unavailable"}
LEGAL = "corporate_site_candidate_only"
QUERY_VERSION = "short_name_locality_v2"
THIRD_PARTY_HOSTS = frozenset({
    "fedresurs.ru", "sudrf.cntd.ru", "tbank.ru", "dolgi.ru", "check.tochka.com",
    "vsem-podryad.ru", "trudvsem.ru", "vtbreg.ru",
})
# Full and abbreviated legal-form prefixes only. No person/contact field read.
LEGAL_PREFIX = re.compile(r"^(?:ОБЩЕСТВО\s+С\s+ОГРАНИЧЕННОЙ\s+ОТВЕТСТВЕННОСТЬЮ|(?:ПУБЛИЧНОЕ\s+)?АКЦИОНЕРНОЕ\s+ОБЩЕСТВО|ООО|ПАО|АО|ЗАО|ОАО)\b\s*", re.I)
GENERIC_WORDS = frozenset({"торговый", "дом", "компания", "центр", "группа", "сервис", "проект", "магазин", "завод", "торг", "строй", "металл", "пром", "производство"})


def short_name(legal_name):
    if not isinstance(legal_name, str) or not 1 <= len(legal_name) <= 300:
        return ""
    # Strip the form and quotation marks, not other words. No search operator
    # punctuation, URLs, line breaks or unbounded values can reach query.
    raw = LEGAL_PREFIX.sub("", legal_name.strip()).strip(' \t"«»„“”')
    if not re.fullmatch(r"[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9 -]{1,99}", raw):
        return ""
    raw = " ".join(raw.split())
    return raw if any(ch.isalpha() for ch in raw) else ""


def distinctive_name(name):
    words = [w for w in re.findall(r"[a-zа-яё]+", name.casefold()) if w not in GENERIC_WORDS]
    return any(len(w) >= 5 for w in words) or sum(len(w) >= 3 for w in words) >= 2


def safe_locality(db, cid):
    cols = {row[1] for row in db.execute("PRAGMA table_info(companies)")}
    # Do not read address, director/phone, or other free-text fields at all.
    citycol = "city" if "city" in cols else "''"
    regioncol = "region" if "region" in cols else "''"
    city, region = db.execute(f"SELECT {citycol},{regioncol} FROM companies WHERE id=?", (cid,)).fetchone()
    known_regions = {x.casefold():x for x in regions.INN_REGIONS.values()}
    cities = {**regions.CITY_REGIONS, **regions.FEDERAL_CITIES}
    def key(v):
        return v.strip().casefold() if isinstance(v,str) else ""
    known_cities = {key(x): (x,y) for x,y in cities.items() if re.fullmatch(r"[А-ЯЁ -]{2,64}", x)}
    c = known_cities.get(key(city)); r = known_regions.get(key(region))
    # FNS main branch stores region in the city-like field: recognize explicitly.
    r_from_city = known_regions.get(key(city))
    if c and r and key(c[1]) != key(r):
        return ""
    if r and r_from_city and key(r) != key(r_from_city):
        return ""
    if c:
        return c[0]
    return r or r_from_city or ""



def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def open_readonly(path):
    p = Path(path).resolve(strict=True)
    if not p.is_file():
        raise ValueError("database path is not a file")
    return sqlite3.connect(p.as_uri() + "?mode=ro", uri=True)


def eligible(db, owner, run_id, cid):
    """Reuse the stronger corporate-only legal identity gate; no provider call."""
    b = api_fns._binding(db, cid, owner, run_id)
    if not b:
        return None
    if not discovery._exists(db):
        raise ValueError("missing discovery schema")
    # Any old observation for this exact legal entity is authoritative, even if
    # corrupt/expired, ambiguous, or from a different run. Do not retry it here.
    if db.execute(
        "SELECT 1 FROM company_site_discoveries WHERE owner COLLATE BINARY=? "
        "AND inn=? LIMIT 1", (owner, b[3]),
    ).fetchone():
        return None
    for table in ("company_site_identity_checks", "company_api_fns_observations"):
        if api_fns._exists(db, table):
            if db.execute(f"SELECT 1 FROM {table} WHERE owner COLLATE BINARY=? AND inn=? LIMIT 1",
                          (owner, b[3])).fetchone():
                return None
    # Exact current scope and existing schema validation, no insert.
    placeholder = {"inn": b[3], "legal_name": b[4], "observed_on": date.today().isoformat(),
                   "status": "not_checked", "candidates": []}
    try:
        planned, _, _ = discovery.plan(db, owner, run_id, [placeholder])
    except ValueError:
        return None
    if len(planned) != 1 or planned[0][0] != b[:-1]:
        return None
    short = short_name(b[4])
    if not short:
        return None
    return {"company_id": cid, "inn": b[3], "legal_name": b[4], "ogrn": b[5],
            "short_name": short, "locality": safe_locality(db,cid)}


def prepare(db, owner, run_id, limit, attempted=(), *, exclude_cards=()):
    if not isinstance(owner, str) or not owner or type(run_id) is not int or run_id < 1:
        raise ValueError("invalid scope")
    if type(limit) is not int or limit not in {10, 50}:
        raise ValueError("limit must explicitly be 10 or 50")
    run = db.execute(
        "SELECT status,source FROM runs WHERE id=? AND owner COLLATE BINARY=?",
        (run_id, owner),
    ).fetchone()
    if not run or tuple(run)[0] not in {"done", "partial"} or tuple(run)[1] != "msp":
        raise ValueError("only own settled FNS run")
    if db.execute("SELECT COUNT(*) FROM runs WHERE status NOT IN "
                  "('done','partial','error','cancelled') OR (status='cancelled' AND coalesce(finished_at,'')='')").fetchone()[0]:
        raise ValueError("active run")
    rows = db.execute("SELECT id FROM companies WHERE run_id=? ORDER BY id LIMIT 301", (run_id,)).fetchall()
    if len(rows) > 300:
        raise ValueError("run exceeds 300 cards")
    if any(type(cid) is not int or cid < 1 for cid in exclude_cards):
        raise ValueError("invalid excluded card")
    exclusions = sorted(set(exclude_cards))
    run_cards = {row[0] for row in rows}
    if not set(exclusions).issubset(run_cards):
        raise ValueError("excluded card does not belong to run")
    denied = set(attempted)
    # Excluding a card also excludes the corresponding legal entity if a
    # duplicate somehow exists; never substitute another card for that INN.
    for cid in exclusions:
        row = db.execute("SELECT inn FROM companies WHERE id=? AND run_id=?", (cid,run_id)).fetchone()
        if row and row[0]:
            denied.add(row[0])
    selected = []
    eligible_count = 0
    for row in rows:
        if row[0] in exclusions:
            continue
        item = eligible(db, owner, run_id, row[0])
        if not item or item["inn"] in denied:
            continue
        eligible_count += 1
        if len(selected) < limit:
            selected.append(item)
    return {"owner": owner, "run_id": run_id, "limit": limit,
            "eligible_count": eligible_count, "exclude_cards": exclusions, "query_version": QUERY_VERSION, "selected": selected}


def open_journal(path, *, create=False):
    """A stable, explicit private journal is required; no overwrite/retry."""
    p = Path(path)
    if not p.is_absolute() or p.is_symlink() or not p.parent.is_dir():
        raise ValueError("invalid absolute journal path")
    if create:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        os.close(fd)
    elif not p.is_file():
        raise ValueError("journal missing; initialize it explicitly")
    db = sqlite3.connect(p, timeout=1)
    if create:
        with db:
            db.execute("CREATE TABLE attempts(owner TEXT NOT NULL, inn TEXT NOT NULL, "
                       "run_id INTEGER NOT NULL, company_id INTEGER NOT NULL, reservation TEXT NOT NULL, "
                       "state TEXT NOT NULL CHECK(state IN ('reserved','finished')), "
                       "result TEXT, retained_hosts INTEGER, seen_hosts INTEGER, "
                       "PRIMARY KEY(owner,inn))")
            db.execute("CREATE TABLE pilot_lock(id INTEGER PRIMARY KEY CHECK(id=1), token TEXT NOT NULL)")
    try:
        db.execute("SELECT 1 FROM attempts LIMIT 1")
        db.execute("SELECT 1 FROM pilot_lock LIMIT 1")
    except sqlite3.Error:
        db.close()
        raise ValueError("invalid journal")
    return db


def attempted_inns(journal, owner):
    return [x[0] for x in journal.execute(
        "SELECT inn FROM attempts WHERE owner COLLATE BINARY=?", (owner,))]


def reserve(journal, plan, item):
    """Commit first; even a crashed/uncertain POST may never be reissued."""
    with journal:
        journal.execute("INSERT INTO attempts(owner,inn,run_id,company_id,reservation,state) "
                        "VALUES(?,?,?,?,?,'reserved')",
                        (plan["owner"], item["inn"], plan["run_id"], item["company_id"], digest(plan)))


def record(journal, owner, row, seen_hosts):
    with journal:
        wrote = journal.execute(
            "UPDATE attempts SET state='finished',result=?,retained_hosts=?,seen_hosts=? "
            "WHERE owner COLLATE BINARY=? AND inn=? AND state='reserved'",
            (canonical(row), len(row["candidates"]), seen_hosts, owner, row["inn"]),
        ).rowcount
        if wrote != 1:
            raise ValueError("attempt reservation lost")


def journal_rows(journal, owner, run_id, reservation=None):
    if not isinstance(reservation,str) or not re.fullmatch(r"[a-f0-9]{64}",reservation):
        raise ValueError("exact plan hash required for v2 export")
    rows = [json.loads(row[0]) for row in journal.execute(
        "SELECT result FROM attempts WHERE owner COLLATE BINARY=? AND run_id=? "
        "AND state='finished' AND reservation=? ORDER BY company_id", (owner, run_id, reservation))]
    if any(candidate_url(c["source_url"]) is None for r in rows for c in r["candidates"]):
        raise ValueError("journal contains disallowed candidate; export refused")
    return rows


class ProviderFailure(Exception):
    def __init__(self, state, code):
        if state not in STOP_STATES:
            raise ValueError("bad provider state")
        self.state, self.code = state, code
        super().__init__(code)


class HttpProvider:
    """Live provider construction happens only after explicit operator approval."""
    def __init__(self, key):
        if not isinstance(key, str) or not key or len(key) > 512 or any(ord(x)<33 for x in key):
            raise ValueError("FIRECRAWL_API_KEY missing or invalid")
        self._key = key

    def _json_request(self, path, method, payload=None):
        import requests
        try:
            with requests.request(method, BASE + path,
                                  headers={"Authorization": "Bearer " + self._key,
                                           "Content-Type": "application/json"},
                                  json=payload, stream=True, allow_redirects=False,
                                  timeout=(5, 25)) as response:
                if response.status_code != 200:
                    restricted = 400 <= response.status_code < 500
                    raise ProviderFailure("source_restricted" if restricted else "source_unavailable",
                                          "http_" + str(response.status_code))
                chunks = []
                size = 0
                for chunk in response.iter_content(chunk_size=8192):
                    size += len(chunk)
                    if size > MAX_RESPONSE:
                        raise ProviderFailure("source_unavailable", "oversized_response")
                    chunks.append(chunk)
                data = json.loads(b"".join(chunks))
        except ProviderFailure:
            raise
        except (requests.RequestException, ValueError, UnicodeError):
            raise ProviderFailure("source_unavailable", "network_or_malformed") from None
        if type(data) is not dict or data.get("success") is not True:
            raise ProviderFailure("source_unavailable", "provider_outcome_unknown")
        return data

    def credits(self):
        return self._json_request("/team/credit-usage", "GET")

    def search(self, query):
        return self._json_request("/search", "POST", {"query": query, "sources": ["web"], "limit": LIMIT, "domainTools": False})


def credit_state(provider):
    raw = provider.credits()
    if type(raw) is not dict or raw.get("success") is not True or type(raw.get("data")) is not dict:
        raise ProviderFailure("source_unavailable", "credit_schema_unknown")
    data = raw["data"]
    cap, remaining = data.get("planCredits"), data.get("remainingCredits")
    if type(cap) is not int or cap != FREE_PLAN_CREDITS or type(remaining) is not int or not 0 <= remaining <= cap:
        raise ProviderFailure("source_restricted", "not_exact_free_plan_credit_shape")
    period = (data.get("billingPeriodStart"), data.get("billingPeriodEnd"))
    if not all(isinstance(v, str) and 1 <= len(v) <= 64 for v in period):
        raise ProviderFailure("source_unavailable", "billing_period_unknown")
    return remaining, period


def query_for(item):
    # No INN in search: name+locality targets corporate websites, not registry listings.
    locality = item["locality"]
    return " ".join(x for x in (f'"{item["short_name"]}"', locality, "официальный сайт") if x)


def candidate_url(url):
    if not isinstance(url, str) or len(url)>500 or not url.isascii():
        return None
    try:
        p = urlsplit(url)
        host = p.hostname
        if not host or "." not in host or p.scheme != "https" or p.netloc != host:
            return None
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            return None
        if host.rsplit(".", 1)[-1] in {"localhost", "local", "internal", "test", "invalid", "onion"}:
            return None
        if any(host == d or host.endswith("."+d) for d in THIRD_PARTY_HOSTS) or identity._aggregator(host) or sitesearch.is_aggregator(url):
            return None
        if p.query or p.fragment or identity.NON_PAGE_RE.search(p.path) or identity.NO_LINK_RE.search(p.path):
            return None
        if not p.path:
            url += "/"
        return discovery._source_url(url)
    except (ValueError, TypeError):
        return None


def candidate_manifest(item, response, *, today=None):
    """Retain URL-only candidate(s), never provider snippets or site proof."""
    today = today or date.today()
    if type(response) is not dict or response.get("success") is not True or type(response.get("data")) is not dict:
        raise ProviderFailure("source_unavailable", "search_schema_unknown")
    hits = response["data"].get("web")
    if type(hits) is not list or len(hits) > LIMIT:
        raise ProviderFailure("source_unavailable", "search_schema_unknown")
    # Only use a reported exact INN or whole normalized legal name as a result
    # relevance gate. These snippets are NOT verification, and never persisted.
    exact_name = guard._identity_norm(item["legal_name"])
    name_pat = r"(?<![\w-])" + re.escape(exact_name) + r"(?![\w-])"
    inn_pat = r"(?<!\d)" + re.escape(item["inn"]) + r"(?!\d)"
    short = item["short_name"]
    short_pat = (r"(?<![\w-])" + re.escape(guard._identity_norm(short)) + r"(?![\w-])"
                 if distinctive_name(short) else None)
    hosts = {}
    for hit in hits:
        if type(hit) is not dict or not isinstance(hit.get("url"), str):
            raise ProviderFailure("source_unavailable", "search_hit_unknown")
        snippet = " ".join(v[:1000] for v in (hit.get("title"),hit.get("description")) if isinstance(v,str))
        normalized = guard._identity_norm(snippet)
        if not (re.search(inn_pat, snippet) or re.search(name_pat, normalized)
                or (short_pat and re.search(short_pat, normalized))):
            continue
        url = candidate_url(hit["url"])
        if url is None:
            continue
        host = urlsplit(url).hostname
        if host not in hosts:
            hosts[host] = {"host": host, "source_url": url, "identity_result": None}
    # If >3 hosts, keep 3 (still ambiguous), record total in journal.
    candidates = list(hosts.values())[:discovery.MAX_CANDIDATES]
    row = {"inn": item["inn"], "legal_name": item["legal_name"], "observed_on": today.isoformat(),
           "status": "candidates_found" if candidates else "no_candidates", "candidates": candidates}
    return discovery.validate(row, today=today, allow_result=False), len(hosts)


def failed_manifest(item, state):
    return discovery.validate({"inn": item["inn"], "legal_name": item["legal_name"],
            "observed_on": date.today().isoformat(), "status": state, "candidates": []},
            allow_result=False)


def execute(db, journal, plan, provider, *, attested_free, expected_sha, pause=time.sleep):
    """Return sanitized progress: no external calls unless the operator bound the plan."""
    if attested_free is not True or expected_sha != digest(plan):
        raise ValueError("explicit free/no-charge attestation and identical plan required")
    token = digest(plan)
    # One operator process per stable journal. A process crash leaves a lock
    # for explicit reconciliation; no automatic removal or retry.
    with journal:
        journal.execute("INSERT INTO pilot_lock VALUES(1,?)", (token,))
    try:
        return _execute_locked(db, journal, plan, provider, pause)
    finally:
        with journal:
            journal.execute("DELETE FROM pilot_lock WHERE id=1 AND token=?", (token,))


def _execute_locked(db, journal, plan, provider, pause):
    # Check planning state against latest DB and journal immediately before first call.
    if prepare(db, plan["owner"], plan["run_id"], plan["limit"], attempted_inns(journal, plan["owner"]),
               exclude_cards=plan["exclude_cards"]) != plan:
        raise ValueError("plan changed")
    if not plan["selected"]:
        return {"attempted": 0, "stop": "no_eligible"}
    count = 0
    latest, period = credit_state(provider)
    if latest < CREDITS * len(plan["selected"]):
        raise ProviderFailure("source_restricted", "insufficient_credits_for_reserved_plan")
    for item in plan["selected"]:
        if count:
            # Recheck after throttling and immediately before the next request.
            # Any concurrent consumption or change in period terminates the pilot.
            try:
                current, current_period = credit_state(provider)
            except ProviderFailure as exc:
                return {"attempted": count, "stop": exc.code}
            if current != latest or current_period != period:
                return {"attempted": count, "stop": "concurrent_credit_change"}
        if eligible(db, plan["owner"], plan["run_id"], item["company_id"]) != item:
            return {"attempted": count, "stop": "scope_changed"}
        if db.execute("SELECT COUNT(*) FROM runs WHERE status NOT IN "
                      "('done','partial','error','cancelled') OR (status='cancelled' AND coalesce(finished_at,'')='')").fetchone()[0]:
            return {"attempted": count, "stop": "active_run"}
        # Every request requires remaining budget for the entire unattempted batch.
        if latest < CREDITS * (len(plan["selected"]) - count):
            return {"attempted": count, "stop": "insufficient_remaining_credits"}
        reserve(journal, plan, item)
        count += 1
        try:
            row, seen = candidate_manifest(item, provider.search(query_for(item)))
        except ProviderFailure as exc:
            record(journal, plan["owner"], failed_manifest(item, exc.state), 0)
            return {"attempted": count, "stop": exc.code}
        except Exception:
            # Unknown external failure: never repeat. No external error substrings in artifacts/log.
            record(journal, plan["owner"], failed_manifest(item, "source_unavailable"), 0)
            return {"attempted": count, "stop": "search_uncertain"}
        record(journal, plan["owner"], row, seen)
        try:
            remaining, now_period = credit_state(provider)
        except ProviderFailure as exc:
            return {"attempted": count, "stop": exc.code}
        # Concurrent use, new period, or unexpected charge -> stop rather than exceed.
        if now_period != period or not 0 <= latest - remaining <= CREDITS:
            return {"attempted": count, "stop": "credit_delta_or_period_changed"}
        latest = remaining
        if count < len(plan["selected"]):
            pause(3)
    return {"attempted": count, "stop": "complete", "remaining_credits": latest}


def write_new_json(path, rows):
    p = Path(path)
    if not p.is_absolute() or p.is_symlink() or not p.parent.is_dir():
        raise ValueError("invalid absolute output path")
    fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(rows, file, ensure_ascii=False, indent=2)
        file.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--owner")
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--limit", type=int, choices=[10, 50])
    parser.add_argument("--exclude-card", type=int, action="append", default=[],
                        help="repeatable card ID to exclude; same IDs required on execute")
    parser.add_argument("--journal", required=True, type=Path)
    parser.add_argument("--init-journal", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--expect-plan-sha256")
    parser.add_argument("--attest-free-no-charge", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--export-journal", action="store_true")
    args = parser.parse_args()
    if args.init_journal:
        if args.execute or args.export_journal or args.db or args.owner or args.run_id or args.limit or args.exclude_card or args.output or args.expect_plan_sha256 or args.attest_free_no_charge:
            parser.error("initialization must be standalone")
        parser.error("v2 requires existing prior pilot journal; do not initialize a new journal")
    if not args.owner or not args.run_id:
        parser.error("owner and run id are required")
    if args.export_journal:
        if not args.output or not args.expect_plan_sha256 or args.execute or args.db or args.limit or args.exclude_card or args.attest_free_no_charge:
            parser.error("journal export requires owner/run/output and exact plan SHA256")
        with closing(open_journal(args.journal)) as j:
            rows = journal_rows(j, args.owner, args.run_id, args.expect_plan_sha256)
            write_new_json(args.output, rows)
            print(canonical({"rows":len(rows)}))
        return
    if not args.db or not args.limit:
        parser.error("DB and explicit limit required")
    if args.execute:
        if not args.expect_plan_sha256 or not args.attest_free_no_charge or not args.output:
            parser.error("execute requires plan SHA256, free/no-charge attestation, new output")
        if args.output.exists() or args.output.is_symlink() or not args.output.is_absolute() or not args.output.parent.is_dir():
            parser.error("output must be a new absolute path")
    elif args.expect_plan_sha256 or args.attest_free_no_charge or args.output:
        parser.error("dry run performs no provider calls and prints only scope/counts/hash")
    try:
        with closing(open_readonly(args.db)) as db, closing(open_journal(args.journal)) as journal:
            plan = prepare(db, args.owner, args.run_id, args.limit, attempted_inns(journal,args.owner),
                           exclude_cards=args.exclude_card)
            if not args.execute:
                print(canonical({"mode":"dry_run","scope":LEGAL,"query_version":QUERY_VERSION,"eligible":plan["eligible_count"],
                                 "selected":len(plan["selected"]),"reserve_credits":CREDITS*len(plan["selected"]),
                                 "excluded_card_ids":plan["exclude_cards"],
                                 "plan_sha256":digest(plan),"company_ids":[x["company_id"] for x in plan["selected"]]}))
                return
            # Explicit flag is attestation, not a conclusion inferred from planCredits.
            if args.expect_plan_sha256 != digest(plan):
                raise ValueError("plan changed")
            provider = HttpProvider(os.environ.get("FIRECRAWL_API_KEY"))
            try:
                result = execute(db, journal, plan, provider, attested_free=True,
                                 expected_sha=args.expect_plan_sha256)
            except ProviderFailure as exc:
                result = {"attempted":0,"stop":exc.code}
            rows = journal_rows(journal,args.owner,args.run_id,digest(plan))
            write_new_json(args.output, rows)
            print(canonical({**result,"output_rows":len(rows),"mode":"candidate_only"}))
    except (ValueError, OSError, sqlite3.Error):
        # No raw DB, key, query or response body in console/errors.
        raise SystemExit("Pilot stopped: invalid scope, local I/O, or changed plan. Review the private attempt journal; do not retry an uncertain reservation.")


if __name__ == "__main__":
    main()
