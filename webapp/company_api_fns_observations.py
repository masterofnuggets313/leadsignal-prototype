"""Append-only owner-scoped sanitized API-FNS corporate site observations.
No networking, raw response, credentials, contacts, role proofs or site approval.
"""
import argparse,hashlib,json,sqlite3
from pathlib import Path
from contextlib import closing
from datetime import date
from urllib.parse import urlsplit
from leadgen import public_company_pdf as guard,corporate_identity as identity
from webapp import company_site_discovery as discovery
from webapp.recover_imported_company_sites import _inn,_name,_host
TABLE="company_api_fns_observations"
SOURCE="https://api-fns.ru/api/egr"
STATES={"candidates_found","no_candidates","source_unavailable","source_restricted","rejected_identity","unsupported_site"}
FIELDS={"id","inn","legal_name","ogrn","provider_legal_name","observed_on","status","candidates"}
MAX_ROWS=100
def _json(obj):return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"))
def _exists(conn,table=TABLE):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone())
def initialize(conn):
    with conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS company_api_fns_observations(
          observation_id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, company_id INTEGER NOT NULL, run_id INTEGER NOT NULL,
          inn TEXT NOT NULL, legal_name TEXT NOT NULL, ogrn TEXT NOT NULL,
          payload TEXT NOT NULL, eligible_at_seed INTEGER NOT NULL CHECK(eligible_at_seed IN (0,1)),
          UNIQUE(owner,company_id,run_id,inn,legal_name,ogrn,payload))""")
def _ogrn(x):
    return isinstance(x,str) and len(x)==13 and x.isascii() and x.isdigit() and int(x[:12])%11%10==int(x[-1])
def validate(p,*,today=None):
    today=today or date.today()
    if type(p) is not dict or set(p)!=FIELDS or type(p["id"]) is not int or p["id"]<=0 or not _inn(p["inn"]) or not _name(p["legal_name"]) or not _ogrn(p["ogrn"]):
        raise ValueError("invalid scope")
    d=date.fromisoformat(p["observed_on"])
    if p["observed_on"]!=d.isoformat() or not 0<=(today-d).days<=90:raise ValueError("invalid date")
    status=p["status"]; pn=p["provider_legal_name"];cs=p["candidates"]
    if status not in STATES or type(cs) is not list or len(cs)>3 or (bool(cs)!=(status=="candidates_found")):
        raise ValueError("invalid outcome")
    if status in {"candidates_found","no_candidates","unsupported_site"}:
        if not _name(pn) or guard._identity_norm(pn)!=guard._identity_norm(p["legal_name"]):raise ValueError("provider name differs")
    elif pn!="":raise ValueError("failed outcome must not carry provider name")
    seen=set()
    for c in cs:
        if type(c) is not dict or set(c)!={"host","source_url"}:raise ValueError("invalid candidate")
        host=c["host"];url=c["source_url"]
        if not _host(host) or identity._aggregator(host) or host in seen:raise ValueError("bad or duplicate host")
        seen.add(host)
        guard._url("https://"+host+"/",host)
        if url!="" and urlsplit(discovery._source_url(url)).hostname!=host:raise ValueError("candidate host mismatch")
    return p
def _binding(conn,cid,owner,rid=None):
    b=discovery.scope(conn,cid,owner,rid)
    if not b:return None
    r=conn.execute("SELECT ogrn,legal_status FROM companies WHERE id=?",(cid,)).fetchone()
    if not r or not _ogrn(r[0]) or r[1]!="ACTIVE":return None
    # Verified registry evidence independently binds exact INN/name/OGRN.
    rows=list(conn.execute("""SELECT source_type,url,quote,method,match_basis,reliability,
      datetime(received_at) BETWEEN datetime('now','-180 days') AND datetime('now')
      FROM evidences WHERE entity_type='company' AND entity_id=? AND fact='legal_entity'""",(cid,)))
    if len(rows)!=1:return None
    typ,url,quote,method,basis,trust,fresh=rows[0]
    suffix=" (\u0418\u041d\u041d "+b[3]+", \u041e\u0413\u0420\u041d "+r[0]+")"
    if (typ,url,method,basis,trust,fresh)!=("registry","https://egrul.nalog.ru/?inn="+b[3],"registry_lookup","inn","confirmed",1) or not isinstance(quote,str) or not quote.endswith(suffix) or guard._identity_norm(quote[:-len(suffix)])!=guard._identity_norm(b[4]):
        return None
    return (*b,r[0])
def _all(conn,b):
    if not _exists(conn):return []
    return list(conn.execute("SELECT payload,eligible_at_seed FROM "+TABLE+" WHERE owner COLLATE BINARY=? AND company_id=? AND run_id=? AND inn=? AND legal_name=? AND ogrn=? ORDER BY observation_id",b))
def _raw(conn,b):
    rows=_all(conn,b)
    return rows[-1] if rows else None
def _prior_allows(conn,b):
    if not discovery._exists(conn):return True
    raw=conn.execute("SELECT snapshot FROM company_site_discoveries WHERE owner COLLATE BINARY=? AND company_id=? AND run_id=? AND inn=? AND legal_name=?",b[:-1]).fetchone()
    if not raw:return True
    try:
        p=json.loads(raw[0])
        return p.get("status") in {"no_candidates","not_checked"} and p.get("candidates")==[]
    except (ValueError,TypeError,AttributeError):return False
def _host_attempt(conn,host):
    if not _exists(conn,"company_site_identity_checks"):return False
    bare=host[4:] if host.startswith("www.") else host
    return bool(conn.execute("SELECT 1 FROM company_site_identity_checks WHERE candidate_host IN (?,?) LIMIT 1",(bare,"www."+bare)).fetchone())
def _load(conn,cid,owner,rid=None):
    try:
        b=_binding(conn,cid,owner,rid)
        if not b:return None
        row=_raw(conn,b)
        if not row:return None
        return b,validate(json.loads(row[0])),row[1]
    except (ValueError,TypeError):return None
def candidate(conn,cid,owner,rid=None):
    v=_load(conn,cid,owner,rid)
    if not v:return None
    b,p,enabled=v
    if not enabled or not _prior_allows(conn,b) or p["status"]!="candidates_found" or len(p["candidates"])!=1 or (date.today()-date.fromisoformat(p["observed_on"])).days>7:return None
    return p["candidates"][0]
def projection(conn,cid,owner):
    v=_load(conn,cid,owner)
    if not v:return None
    b,p,enabled=v
    previous=[]
    for raw,_ in _all(conn,b)[:-1]:
        old=json.loads(raw)
        previous.append({"observed_on":old["observed_on"],"status":old["status"],"history_only":True})
    return {"provider":"API-FNS (DaMIA)","source_url":SOURCE,"observed_on":p["observed_on"],"status":p["status"],"candidates":p["candidates"],"history_only":not bool(candidate(conn,cid,owner)), "scope":"corporate_candidate_only","source_approval":"not_approved","previous":previous}
def plan(conn,owner,rid,rows):
    if not _exists(conn):raise ValueError("initialize schema")
    if not isinstance(owner,str) or not owner or type(rid) is not int or rid<=0 or type(rows) is not list or not 1<=len(rows)<=MAX_ROWS:raise ValueError("invalid manifest")
    seen=set();planned=[];already=0
    for p in rows:
        p=validate(p);cid=p["id"]
        if cid in seen:raise ValueError("duplicate card")
        seen.add(cid)
        b=_binding(conn,cid,owner,rid)
        if b!=(owner,cid,rid,p["inn"],p["legal_name"],p["ogrn"]):raise ValueError("exact corporate scope unavailable")
        old=_all(conn,b)
        if old:
            if any(raw==_json(p) for raw,_ in old):already+=1;continue
            # Exactly one explicit clarification of unsupported input shape.
            first=json.loads(old[0][0])
            if len(old)!=1 or first["status"]!="unsupported_site" or not 0<=(date.fromisoformat(p["observed_on"])-date.fromisoformat(first["observed_on"])).days<=1:
                raise ValueError("immutable provider observation conflict")
        if (date.today()-date.fromisoformat(p["observed_on"])).days>7:raise ValueError("stale seed")
        prior_identity=_exists(conn,"company_site_identity_checks") and conn.execute("SELECT 1 FROM company_site_identity_checks WHERE company_id=? LIMIT 1",(cid,)).fetchone()
        enabled=int(bool(_prior_allows(conn,b) and not prior_identity and len(p["candidates"])==1 and not _host_attempt(conn,p["candidates"][0]["host"])))
        planned.append((b,p,enabled))
    counts={"input":len(rows),"insert":len(planned),"already_present":already,"actionable":sum(x[2] for x in planned)}
    return planned,counts,hashlib.sha256(_json([planned,counts]).encode()).hexdigest()
def apply(conn,owner,rid,rows,digest):
    conn.execute("BEGIN IMMEDIATE")
    try:
        planned,counts,actual=plan(conn,owner,rid,rows)
        if actual!=digest:raise ValueError("plan changed")
        for b,p,enabled in planned:
            conn.execute("INSERT INTO "+TABLE+" (owner,company_id,run_id,inn,legal_name,ogrn,payload,eligible_at_seed) VALUES(?,?,?,?,?,?,?,?)",(*b,_json(p),enabled))
        conn.commit();return counts
    except Exception:conn.rollback();raise
def main():
    a=argparse.ArgumentParser(description=__doc__);a.add_argument("--db",required=True,type=Path)
    a.add_argument("--init-schema",action="store_true");a.add_argument("--owner");a.add_argument("--run-id",type=int)
    a.add_argument("--pilot",type=Path);a.add_argument("--apply",action="store_true");a.add_argument("--expect-plan-sha256")
    x=a.parse_args()
    if x.init_schema:
        if x.owner or x.run_id or x.pilot or x.apply or x.expect_plan_sha256:a.error("standalone migration")
    elif not x.owner or not x.run_id or not x.pilot or x.apply!=bool(x.expect_plan_sha256):a.error("owner/run/pilot and exact apply fingerprint required")
    uri=x.db.resolve(strict=True).as_uri()+("?mode=rw" if x.apply or x.init_schema else "?mode=ro")
    with closing(sqlite3.connect(uri,uri=True)) as c:
        if x.init_schema:initialize(c);print(_json({"mode":"initialized"}));return
        if x.pilot.stat().st_size>500_000:raise ValueError("pilot too large")
        rows=json.loads(x.pilot.read_text(encoding="utf-8"))
        if x.apply:print(_json({"mode":"applied",**apply(c,x.owner,x.run_id,rows,x.expect_plan_sha256)}))
        else:
            c.execute("BEGIN");_,counts,digest=plan(c,x.owner,x.run_id,rows);print(_json({"mode":"dry_run","plan_sha256":digest,**counts}))
if __name__=="__main__":main()