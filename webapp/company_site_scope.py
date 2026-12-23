"""Shared narrow site eligibility for completed or genuinely terminal partial cards."""
from __future__ import annotations

import re
from leadgen.public_company_pdf import _identity_norm
from webapp.recover_imported_company_sites import _inn, _name

def eligible_settled_card(conn,cid,owner,run_id,inn,legal_name,confirmed,state,*,require_registry_proof=False):
    """Partial is not done: require its exact card and sole completed job proof.

    No writes, no external lookups, no inferred company identity. Existing done
    behavior remains unchanged subject to exact owner/run/card scope. Callers
    may explicitly demand the same job + fresh registry proof for done cards.
    """
    if (type(cid) is not int or cid<=0 or type(run_id) is not int or run_id<=0
            or not isinstance(owner,str) or not owner or confirmed!=1
            or not _inn(inn) or not _name(legal_name) or state not in ('done','partial')):
        return False
    actual=conn.execute("""SELECT c.inn,c.legal_name,c.entity_confirmed,r.status
        FROM companies c JOIN runs r ON r.id=c.run_id
        WHERE c.id=? AND c.run_id=? AND r.owner COLLATE BINARY=?""",
        (cid,run_id,owner)).fetchone()
    if not actual or tuple(actual)!=(inn,legal_name,confirmed,state):
        return False
    if conn.execute("SELECT count(*) FROM companies WHERE run_id=? AND inn=?",(run_id,inn)).fetchone()[0]!=1:
        return False
    if state=='done' and not require_registry_proof:
        return True
    # A card may be left behind by a failed/cancelled or interrupted job.
    # Require exactly one job globally bound to this card and this run.
    jobs=list(conn.execute("""SELECT run_id,stage,
        CASE WHEN datetime(finished_at) IS NOT NULL AND datetime(finished_at)<=datetime('now')
             THEN 1 ELSE 0 END FROM jobs WHERE company_id=?""",(cid,)))
    if len(jobs)!=1 or jobs[0][0]!=run_id or jobs[0][1] not in ('done','partial') or jobs[0][2]!=1:
        return False
    if conn.execute("SELECT legal_status FROM companies WHERE id=?",(cid,)).fetchone()[0]!='ACTIVE':
        return False
    records=list(conn.execute("""SELECT source_type,url,quote,method,match_basis,reliability,
        CASE WHEN datetime(received_at) IS NOT NULL AND datetime(received_at)<=datetime('now')
             AND datetime(received_at)>=datetime('now','-180 days') THEN 1 ELSE 0 END
        FROM evidences WHERE entity_type='company' AND entity_id=? AND fact='legal_entity'""",(cid,)))
    if len(records)!=1:
        return False
    typ,url,quote,method,basis,reliability,fresh=records[0]
    if (typ,url,method,basis,reliability,fresh)!=('registry','https://egrul.nalog.ru/?inn='+inn,'registry_lookup','inn','confirmed',1):
        return False
    match=re.fullmatch(r"(.+) \(\u0418\u041d\u041d "+re.escape(inn)+r", \u041e\u0413\u0420\u041d (?:[0-9]{13}|-)\)",quote or "")
    return bool(match and _identity_norm(match.group(1))==_identity_norm(legal_name))