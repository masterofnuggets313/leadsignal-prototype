"""Corporate-site discovery from an explicit local corporate index or operator-reviewed pilot.
No provider credentials, page content, personal data or universal-search scraping.
An index result is only a candidate, never a proof or a domain approval.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from leadgen import corporate_identity as identity
from leadgen import public_company_pdf as guard
from webapp.company_site_scope import eligible_settled_card
from webapp.recover_imported_company_sites import _row,_observations,_inn,_name,_host,IMPORT_FACT,APPROVED_FACT

TABLE="company_site_discoveries"
MAX_ROWS=100
MAX_INDEX_BYTES=1_000_000
MAX_CANDIDATES=3
DAY=86400
ENV="LEADSIGNAL_CORPORATE_SITE_INDEX"
ENV_OWNER="LEADSIGNAL_CORPORATE_SITE_INDEX_OWNER"

def _configured_for_owner(owner):
    bound=os.environ.get(ENV_OWNER)
    return bool(os.environ.get(ENV)) and (not bound or bound==owner)
STATES={"candidates_found","no_candidates","not_checked","source_unavailable","source_restricted","missing_config","rejected_identity","recheck_unresolved"}

def _json(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"))

def _exists(conn):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(TABLE,)).fetchone())

def initialize(conn):
    with conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS company_site_discoveries(
          owner TEXT NOT NULL, company_id INTEGER NOT NULL, run_id INTEGER NOT NULL,
          inn TEXT NOT NULL, legal_name TEXT NOT NULL, started_at INTEGER NOT NULL,
          snapshot TEXT NOT NULL, method TEXT NOT NULL,
          PRIMARY KEY(owner,company_id,run_id,inn,legal_name))""")

def scope(conn,cid,owner,run_id=None):
    row=_row(conn,cid,owner,run_id)
    if not row:
        raise ValueError("card scope unavailable")
    cid,inn,name,domain,site_url,confirmed,rid,state=row
    if not eligible_settled_card(conn,cid,owner,rid,inn,name,confirmed,state):
        return None
    if domain or site_url or _observations(conn,cid,IMPORT_FACT) or _observations(conn,cid,APPROVED_FACT):
        return None
    if conn.execute("SELECT count(*) FROM companies WHERE run_id=? AND inn=?",(rid,inn)).fetchone()[0]!=1:
        return None
    return (owner,cid,rid,inn,name)

def _source_url(url):
    if not isinstance(url,str) or not 1<=len(url)<=500 or not url.isascii():
        raise ValueError("invalid source URL")
    h=urlsplit(url).hostname
    if not h or not _host(h):
        raise ValueError("invalid source host")
    p=guard._url(url,h)
    if p.query or p.fragment:
        raise ValueError("source query prohibited")
    return url

def validate(record,today=None,allow_result=True):
    """Fixed schema; at most 3 candidates; exact page result is revalidated by identity module."""
    today=today or date.today()
    if type(record) is not dict or set(record)!={"inn","legal_name","observed_on","status","candidates"}:
        raise ValueError("invalid discovery row")
    if not _inn(record["inn"]) or not _name(record["legal_name"]):
        raise ValueError("invalid company")
    d=date.fromisoformat(record["observed_on"])
    if d.isoformat()!=record["observed_on"] or not 0<=(today-d).days<=90:
        raise ValueError("invalid observation date")
    status=record["status"]
    raw=record["candidates"]
    if status not in STATES or type(raw) is not list or len(raw)>MAX_CANDIDATES or (status=="candidates_found" and not raw) or (raw and status not in {"candidates_found","source_unavailable","source_restricted","recheck_unresolved"}):
        raise ValueError("invalid candidate outcome")
    clean=[]; hosts=set()
    for c in raw:
        if type(c) is not dict or set(c)!={"host","source_url","identity_result"}:
            raise ValueError("invalid candidate")
        h=c["host"]
        if not _host(h) or identity._aggregator(h) or h in hosts:
            raise ValueError("invalid host")
        hosts.add(h)
        guard._url("https://"+h+"/",h)
        url=_source_url(c["source_url"])
        checked=c["identity_result"]
        if checked is not None:
            if status!="candidates_found":raise ValueError("non-actionable candidate cannot carry a result")
            if not allow_result:raise ValueError("index may not carry verification")
            from webapp.company_site_identity_check import _sanitize
            checked=_sanitize(checked,h,today=today)
        clean.append({"host":h,"source_url":url,"identity_result":checked})
    return {"inn":record["inn"],"legal_name":record["legal_name"],"observed_on":d.isoformat(),
            "status":status,"candidates":clean}

def _load(conn,binding):
    if not _exists(conn):return None
    row=conn.execute("""SELECT snapshot,method,started_at FROM company_site_discoveries
      WHERE owner COLLATE BINARY=? AND company_id=? AND run_id=? AND inn=? AND legal_name=?""",binding).fetchone()
    if not row:return None
    try:return (validate(json.loads(row[0])),row[1],row[2])
    except (ValueError,TypeError):return None

def candidate_host(conn,cid,owner,run_id=None):
    b=scope(conn,cid,owner,run_id)
    if not b:return None
    row=_load(conn,b)
    if not row:return None
    p,method,_=row
    cs=p["candidates"]
    if p["status"]!="candidates_found" or len(cs)!=1 or not 0<=(date.today()-date.fromisoformat(p["observed_on"])).days<=7:
        return None
    return cs[0]["host"]

def candidate_page(conn,cid,owner,run_id=None):
    """Only a currently stored unambiguous exact-host source URL, never arbitrary input."""
    host=candidate_host(conn,cid,owner,run_id)
    if not host:return None
    b=scope(conn,cid,owner,run_id)
    record,_,_=_load(conn,b)
    url=record["candidates"][0]["source_url"]
    if urlsplit(url).hostname!=host:return None
    return url

def _local_lookup(inn,name,*,path=None):
    """Read an operator-provided index exactly matching legal INN/name; no external calls."""
    p=path or os.environ.get(ENV)
    empty={"inn":inn,"legal_name":name,"observed_on":date.today().isoformat(),"status":"missing_config","candidates":[]}
    if not p:return empty
    try:
        # Never a request argument. Open only one configured local file.
        f=Path(p)
        if not f.is_absolute() or not f.is_file() or f.stat().st_size>MAX_INDEX_BYTES:
            raise ValueError("bad index")
        with f.open("rb") as stream:data=stream.read(MAX_INDEX_BYTES+1)
        if len(data)>MAX_INDEX_BYTES:raise ValueError("oversized index")
        rows=json.loads(data)
        if type(rows) is not list or len(rows)>5000:raise ValueError("bad index")
        matches=[r for r in rows if type(r) is dict and r.get("inn")==inn]
        if len(matches)==1 and matches[0].get("legal_name")==name:
            match=validate(matches[0],allow_result=False)
            if (date.today()-date.fromisoformat(match["observed_on"])).days<=7:return match
        if matches: return {**empty,"status":"source_unavailable"}
        return {**empty,"status":"no_candidates"}
    except (OSError,ValueError,TypeError):
        return {**empty,"status":"source_unavailable"}

def projection(conn,cid,owner):
    b=scope(conn,cid,owner)
    base={"candidate_host":None,"source_approval":"not_approved","approved_for_role_scan":False,
          "check_available":False,"scope":"exact_page_only"}
    if not b:return {**base,"status":"no_candidate"}
    if not _exists(conn):return {**base,"status":"discovery_missing_config","retry_policy":"not_configured"}
    row=_load(conn,b)
    if not row:
        return {**base,"status":"discovery_not_checked" if _configured_for_owner(owner) else "discovery_missing_config",
                "check_available":_configured_for_owner(owner),"retry_policy":"discovery"}
    p,method,started=row
    cs=p["candidates"]
    status="discovery_"+p["status"]
    if len(cs)>1:status="discovery_ambiguous"
    elif len(cs)==1 and p["status"]=="candidates_found" and not candidate_host(conn,cid,owner):status="discovery_stale"
    return {**base,"status":status,"checked_on":p["observed_on"],
            "discovery_candidates":[{"host":c["host"],"source_url":c["source_url"]} for c in cs],
            "discovery_method":method,"check_available":False,"retry_policy":"manual_review_required"}

def lookup(connect,cid,owner):
    with closing(connect()) as c:
        c.execute("BEGIN IMMEDIATE")
        b=scope(c,cid,owner)
        if not b or not _exists(c) or _load(c,b) or not _configured_for_owner(owner):
            c.rollback();return projection(c,cid,owner)
        # Shared DB cap, not per-process, excluding GET and failed no-config.
        if c.execute("SELECT count(*) FROM company_site_discoveries WHERE started_at>? AND method='local_index'",(int(time.time())-DAY,)).fetchone()[0]>=40:
            c.rollback();return {**projection(c,cid,owner),"check_available":False,"retry_policy":"daily_limit"}
        p=_local_lookup(b[3],b[4])
        c.execute("INSERT INTO company_site_discoveries VALUES(?,?,?,?,?,?,?,?)",(*b,int(time.time()),_json(p),"local_index"))
        c.commit()
        return projection(c,cid,owner)

def plan(conn,owner,rid,rows):
    if not _exists(conn):raise ValueError("initialize schema")
    if not isinstance(rows,list) or not 1<=len(rows)<=MAX_ROWS:raise ValueError("invalid pilot size")
    planned=[]; already=0; seen=set()
    for raw in rows:
        p=validate(raw)
        if p["inn"] in seen:raise ValueError("duplicate INN")
        seen.add(p["inn"])
        cards=conn.execute("""SELECT c.id FROM companies c JOIN runs r ON r.id=c.run_id
          WHERE c.run_id=? AND r.owner COLLATE BINARY=? AND c.inn=? AND c.legal_name=?""",(rid,owner,p["inn"],p["legal_name"])).fetchall()
        if len(cards)!=1:raise ValueError("exact card not found")
        b=scope(conn,cards[0][0],owner,rid)
        if not b:raise ValueError("scope not missing official site")
        old=_load(conn,b)
        if old:
            if old[0]==p and old[1]=="operator_pilot":already+=1;continue
            raise ValueError("conflicting discovery")
        if len(p["candidates"])>1 and any(x["identity_result"] is not None for x in p["candidates"]):
            raise ValueError("ambiguous candidates must not seed verification")
        planned.append((b,p))
    counts={"input":len(rows),"insert":len(planned),"already_present":already}
    digest=hashlib.sha256(_json([planned,counts]).encode()).hexdigest()
    return planned,counts,digest

def apply(conn,owner,rid,rows,digest):
    from webapp import company_site_identity_check as w
    conn.execute("BEGIN IMMEDIATE")
    try:
        planned,counts,current=plan(conn,owner,rid,rows)
        if current!=digest or not w._exists(conn):raise ValueError("fingerprint mismatch or missing identity schema")
        for b,p in planned:
            conn.execute("INSERT INTO company_site_discoveries VALUES(?,?,?,?,?,?,?,?)",(*b,int(time.time()),_json(p),"operator_pilot"))
            for cs in p["candidates"]:
                result=cs["identity_result"]
                if result is None:continue
                account,cid,run,inn,name=b
                host=cs["host"]
                if candidate_host(conn,cid,account,run)!=host:raise ValueError("stale candidate cannot seed check")
                binding=(cid,account,run,inn,name,host)
                if w._last(conn,binding):raise ValueError("conflicting identity history")
                now=int(time.time())
                checked=min(now,int(datetime.fromisoformat(result["checked_on"]).replace(tzinfo=timezone.utc).timestamp())+DAY-1)
                conn.execute("""INSERT INTO company_site_identity_checks
                  (owner,company_id,run_id,inn,legal_name,candidate_host,started_at,finished_at,method,state,result_json)
                  VALUES(?,?,?,?,?,?,?,?,'discovery_pilot','finished',?)""",(account,cid,run,inn,name,host,checked,now,_json(result)))
        conn.commit();return counts
    except Exception:conn.rollback();raise

def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("--db",required=True,type=Path);a.add_argument("--init-schema",action="store_true")
    a.add_argument("--owner");a.add_argument("--run-id",type=int);a.add_argument("--pilot",type=Path)
    a.add_argument("--apply",action="store_true");a.add_argument("--expect-plan-sha256")
    x=a.parse_args()
    if x.init_schema:
        if x.owner or x.run_id or x.pilot or x.apply or x.expect_plan_sha256:a.error("standalone migration")
    elif not x.owner or not x.run_id or not x.pilot or x.apply!=bool(x.expect_plan_sha256):a.error("owner/run/pilot and exact apply fingerprint required")
    uri=x.db.resolve(strict=True).as_uri()+("?mode=rw" if x.apply or x.init_schema else "?mode=ro")
    with closing(sqlite3.connect(uri,uri=True)) as c:
        if x.init_schema:initialize(c);print(_json({"mode":"initialized"}));return
        if x.pilot.stat().st_size>MAX_INDEX_BYTES:raise ValueError("pilot too large")
        rows=json.loads(x.pilot.read_text(encoding="utf-8"))
        if x.apply:print(_json({"mode":"applied",**apply(c,x.owner,x.run_id,rows,x.expect_plan_sha256)}))
        else:
            c.execute("BEGIN");_,counts,digest=plan(c,x.owner,x.run_id,rows)
            print(_json({"mode":"dry_run","plan_sha256":digest,**counts}))

if __name__=="__main__":main()
