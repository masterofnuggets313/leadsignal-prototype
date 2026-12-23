from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sqlite3

import firecrawl_corporate_pilot as pilot
from webapp import company_site_discovery as discovery


def inn_for(n):
    base = f"99{n:07}"
    return base + str(sum(int(a)*b for a,b in zip(base,(2,4,10,3,5,9,4,6,8)))%11%10)


def ogrn_for(n):
    base = f"19999{n:07}"
    return base + str(int(base)%11%10)


def fixture(path, n=3):
    con=sqlite3.connect(path)
    con.executescript("""
      CREATE TABLE runs(id INTEGER PRIMARY KEY, owner TEXT, status TEXT, source TEXT, finished_at TEXT);
      CREATE TABLE companies(id INTEGER PRIMARY KEY, run_id INTEGER, inn TEXT, legal_name TEXT,
        domain TEXT,site_url TEXT,entity_confirmed INTEGER,ogrn TEXT,legal_status TEXT);
      CREATE TABLE evidences(id INTEGER PRIMARY KEY, entity_type TEXT, entity_id INTEGER, fact TEXT,
        source_name TEXT, source_type TEXT, url TEXT, quote TEXT,context TEXT,method TEXT,
        match_basis TEXT,reliability TEXT,extra TEXT,received_at TEXT);
      CREATE TABLE jobs(id INTEGER PRIMARY KEY,run_id INTEGER,company_id INTEGER,stage TEXT,finished_at TEXT);
      CREATE TABLE company_site_identity_checks(owner TEXT,inn TEXT);
    """)
    discovery.initialize(con)
    con.execute("INSERT INTO runs VALUES(1,'owner@example.test','done','msp',datetime('now'))")
    con.execute("INSERT INTO runs VALUES(2,'other@example.test','done','msp',datetime('now'))")
    con.execute("INSERT INTO runs VALUES(3,'owner@example.test','done','list',datetime('now'))")
    for x in range(1,n+1):
        inn,name,ogrn=inn_for(x),f'ООО "Синтетика {x}"',ogrn_for(x)
        con.execute("INSERT INTO companies VALUES(?,1,?,?, '', '',1,?,'ACTIVE')",(x,inn,name,ogrn))
        con.execute("""INSERT INTO evidences(entity_type,entity_id,fact,source_type,url,quote,method,match_basis,reliability,received_at)
          VALUES('company',?,'legal_entity','registry',?,?,'registry_lookup','inn','confirmed',datetime('now'))""",
                    (x,"https://egrul.nalog.ru/?inn="+inn,f"{name} (ИНН {inn}, ОГРН {ogrn})"))
    con.commit()
    con.close()


def credits(n=103,plan=1000,period="2026-12-01"):
    return {"success":True,"data":{"planCredits":plan,"remainingCredits":n,
        "billingPeriodStart":period,"billingPeriodEnd":"2027-01-01"}}


def hits(*rows):
    return {"success":True,"data":{"web":list(rows)}}


class FakeProvider:
    def __init__(self, balances, search_results):
        self.balances=iter(balances)
        self.results=iter(search_results)
        self.queries=[]
        self.credit_calls=0
    def credits(self):
        self.credit_calls+=1
        value=next(self.balances)
        if isinstance(value,Exception):
            raise value
        return value
    def search(self, query):
        self.queries.append(query)
        value=next(self.results)
        if isinstance(value,BaseException):
            raise value
        return value


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.db_path=self.root/"fixture.sqlite"
        self.journal_path=self.root/"attempts.sqlite"
        fixture(self.db_path)
        self.db=pilot.open_readonly(self.db_path)
        self.journal=pilot.open_journal(self.journal_path,create=True)
        self.owner="owner@example.test"
    def tearDown(self):
        self.journal.close()
        self.db.close()
        self.temp.cleanup()
    def prepare(self):
        return pilot.prepare(self.db,self.owner,1,10,pilot.attempted_inns(self.journal,self.owner))
    def runpilot(self, provider, plan=None):
        plan=plan or self.prepare()
        self.last_plan=plan
        return pilot.execute(self.db,self.journal,plan,provider,attested_free=True,
           expected_sha=pilot.digest(plan), pause=lambda _:None)

    def test_exact_scope_readonly_dryrun(self):
        plan=self.prepare()
        self.assertEqual(len(plan["selected"]),3)
        self.assertEqual(plan["selected"][0]["company_id"],1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM company_site_discoveries").fetchone()[0],0)
        self.assertEqual(pilot.attempted_inns(self.journal,self.owner),[])
        for owner,rid in (("other@example.test",1),(self.owner,3)):
            with self.assertRaises(ValueError):
                pilot.prepare(self.db,owner,rid,10)
        with self.assertRaises(sqlite3.OperationalError):
            self.db.execute("UPDATE runs SET status='running'")
        with self.assertRaises(ValueError):
            pilot.prepare(self.db,self.owner,1,20)

    def test_exclusion_bound_to_plan_and_revalidated(self):
        plan=pilot.prepare(self.db,self.owner,1,10,exclude_cards=[2,2])
        self.assertEqual(plan["exclude_cards"],[2])
        self.assertEqual([x["company_id"] for x in plan["selected"]],[1,3])
        expanded=self.prepare()
        original_sha=pilot.digest(plan)
        self.assertNotEqual(original_sha,pilot.digest(expanded))
        provider=FakeProvider([],[])
        for tampered,sha in ((expanded,original_sha),
                            ({**plan,"selected":expanded["selected"]},
                             pilot.digest({**plan,"selected":expanded["selected"]}))):
            with self.assertRaises(ValueError):
                pilot.execute(self.db,self.journal,tampered,provider,attested_free=True,
                             expected_sha=sha,pause=lambda _:None)
        self.assertEqual(provider.credit_calls,0)
        self.assertEqual(provider.queries,[])
        for invalid in ([99],[0],[True]):
            with self.assertRaises(ValueError):
                pilot.prepare(self.db,self.owner,1,10,exclude_cards=invalid)

    def test_old_decision_and_existing_site_excluded(self):
        self.db.close()
        with contextlib.closing(sqlite3.connect(self.db_path)) as writer,writer:
            writer.execute("UPDATE companies SET domain='synthetic.example.com' WHERE id=2")
            writer.execute("INSERT INTO company_site_identity_checks VALUES(?,?)",(self.owner,inn_for(3)))
        self.db=pilot.open_readonly(self.db_path)
        self.assertEqual([x["company_id"] for x in self.prepare()["selected"]],[1])

    def test_bad_evidence_and_active_run(self):
        self.db.close()
        with contextlib.closing(sqlite3.connect(self.db_path)) as writer,writer:
            writer.execute("UPDATE evidences SET quote='unrelated' WHERE entity_id=2")
        self.db=pilot.open_readonly(self.db_path)
        self.assertEqual([x["company_id"] for x in self.prepare()["selected"]],[1,3])
        self.db.close()
        with contextlib.closing(sqlite3.connect(self.db_path)) as writer,writer:
            writer.execute("UPDATE runs SET status='running' WHERE id=2")
        self.db=pilot.open_readonly(self.db_path)
        with self.assertRaises(ValueError):
            self.prepare()

    def test_explicit_attestation_and_sha(self):
        plan=self.prepare()
        provider=FakeProvider([],[])
        for attest,sha in ((False,pilot.digest(plan)),(True,"bad")):
            with self.assertRaises(ValueError):
                pilot.execute(self.db,self.journal,plan,provider,attested_free=attest,
                              expected_sha=sha,pause=lambda _:None)
        self.assertEqual(provider.credit_calls,0)

    def test_credits_guard(self):
        for balance in (credits(5),credits(103,plan=500),credits(103,plan=True)):
            provider=FakeProvider([balance],[])
            with self.assertRaises(pilot.ProviderFailure):
                self.runpilot(provider)
            self.assertEqual(provider.queries,[])
        self.assertEqual(pilot.attempted_inns(self.journal,self.owner),[])

    def test_candidate_schema_exact_hits(self):
        item=self.prepare()["selected"][0]
        record,seen=pilot.candidate_manifest(item,hits(
            {"url":"https://synthetic.example.com/rekvizity","description":f"ИНН {item['inn']}","title":"Synthetic fictional"},
            {"url":"https://synthetic.example.com/about","description":item["legal_name"]},
            {"url":"https://checko.ru/company","description":f"ИНН {item['inn']}"},
            {"url":"https://evil.example.com/?other=1","description":item["legal_name"]},
            {"url":"https://127.0.0.1/","description":item["legal_name"]},
            {"url":"https://unrelated.example.com/our-team","description":"No relevance"},
            {"url":"https://second.example.com/","title":item["legal_name"]},
            {"url":"https://synthetic.example.com/hidden.pdf","title":item["legal_name"]},
        ))
        self.assertEqual(seen,2)
        self.assertEqual(record["status"],"candidates_found")
        self.assertEqual([x["host"] for x in record["candidates"]],["synthetic.example.com","second.example.com"])
        self.assertTrue(all(x["identity_result"] is None for x in record["candidates"]))
        serialized=json.dumps(record)
        self.assertNotIn("Synthetic fictional",serialized)
        self.assertNotIn("description",serialized)

    def test_v2_query_and_locality(self):
        self.db.close()
        with contextlib.closing(sqlite3.connect(self.db_path)) as writer,writer:
            writer.execute("ALTER TABLE companies ADD COLUMN city TEXT DEFAULT ''")
            writer.execute("ALTER TABLE companies ADD COLUMN region TEXT DEFAULT ''")
            writer.execute("ALTER TABLE companies ADD COLUMN address TEXT DEFAULT ''")
            writer.execute("UPDATE companies SET city=?,region=?,address=? WHERE id=1",("Казань","Республика Татарстан","SECRET street 123"))
            writer.execute("UPDATE companies SET city=?,region=? WHERE id=2",("Fake street 123","Москва"))
            writer.execute("UPDATE companies SET city=?,region=? WHERE id=3",("Казань","Москва"))
        self.db=pilot.open_readonly(self.db_path)
        plan=self.prepare(); items=plan["selected"]
        self.assertEqual(plan["query_version"],pilot.QUERY_VERSION)
        self.assertEqual(items[0]["locality"],"КАЗАНЬ")
        self.assertEqual(items[1]["locality"],"Москва")
        self.assertEqual(items[2]["locality"],"")
        for item in items:
            q=pilot.query_for(item)
            self.assertNotIn(item["inn"],q)
            self.assertNotIn("SECRET",q)
            self.assertNotIn("street",q)
            self.assertNotIn("ООО",q)
            self.assertIn("официальный сайт",q)
        self.assertEqual(pilot.short_name('ООО "Европласт-Ф"'),'Европласт-Ф')
        self.assertEqual(pilot.short_name('ООО "evil:site@example.com"'), '')

    def test_v2_observed_index_replay_and_short_brand(self):
        item=self.prepare()["selected"][0]
        hosts=["fedresurs.ru","sudrf.cntd.ru","www.tbank.ru","www.dolgi.ru","check.tochka.com",
               "vsem-podryad.ru","trudvsem.ru","www.vtbreg.ru","sub.fedresurs.ru","sub.tbank.ru","check.tochka.com"]
        for host in hosts:
            row,seen=pilot.candidate_manifest(item,hits({"url":f"https://{host}/company","title":item["short_name"],"description":item["inn"]}))
            self.assertEqual(seen,0,host)
            self.assertEqual(row["status"],"no_candidates")
        row,seen=pilot.candidate_manifest(item,hits(
            {"url":"https://synthetic.example.com/","title":item["short_name"]},
            {"url":"https://other.example.com/","title":item["short_name"]},
            {"url":"https://unrelated.example.com/","title":"No match"}))
        self.assertEqual(seen,2)
        self.assertEqual(len(row["candidates"]),2)
        self.assertTrue(all(c["identity_result"] is None for c in row["candidates"]))
        generic={**item,"legal_name":'ООО "Торговый дом"',"short_name":"Торговый дом"}
        row,seen=pilot.candidate_manifest(generic,hits({"url":"https://synthetic.example.com/","title":generic["short_name"]}))
        self.assertEqual(seen,0)

    def test_v2_old_attempt_excluded_and_not_exported(self):
        oldplan=self.prepare(); oldplan.pop("query_version")
        olditem=oldplan["selected"][0]
        pilot.reserve(self.journal,oldplan,olditem)
        row,_=pilot.candidate_manifest(olditem,hits({"url":"https://synthetic.example.com/","title":olditem["legal_name"]}))
        pilot.record(self.journal,self.owner,row,1)
        plan=self.prepare()
        self.assertEqual([x["company_id"] for x in plan["selected"]],[2,3])
        self.assertEqual(pilot.journal_rows(self.journal,self.owner,1,pilot.digest(plan)),[])
        with self.assertRaises(ValueError):
            pilot.journal_rows(self.journal,self.owner,1)
        provider=FakeProvider([credits(103),credits(101),credits(101),credits(99)],[hits(),hits()])
        self.runpilot(provider,plan)
        self.assertEqual(len(pilot.journal_rows(self.journal,self.owner,1,pilot.digest(plan))),2)

    def test_more_than_three_remains_ambiguous(self):
        item=self.prepare()["selected"][0]
        manifest,seen=pilot.candidate_manifest(item,hits(*[
          {"url":f"https://synthetic{i}.example.com/","title":item["legal_name"]} for i in range(5)]))
        self.assertEqual(seen,5)
        self.assertEqual(len(manifest["candidates"]),3)
        self.assertEqual(manifest["status"],"candidates_found")

    def test_complete_manifest_not_applied(self):
        plan=self.prepare()
        provider=FakeProvider([credits(103),credits(101),credits(101),credits(99),credits(99),credits(97)],[
          hits({"url":"https://synthetic.example.com/","title":plan["selected"][0]["legal_name"]}),
          hits(),hits()])
        result=self.runpilot(provider,plan)
        self.assertEqual(result["attempted"],3)
        self.assertEqual(result["stop"],"complete")
        self.assertEqual(len(provider.queries),3)
        self.assertEqual(provider.credit_calls,6)
        self.assertEqual(provider.queries,[pilot.query_for(x) for x in plan["selected"]])
        rows=pilot.journal_rows(self.journal,self.owner,1,pilot.digest(self.last_plan))
        self.assertEqual([x["status"] for x in rows],["candidates_found","no_candidates","no_candidates"])
        _,counts,_=discovery.plan(self.db,self.owner,1,rows)
        self.assertEqual(counts["insert"],3)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM company_site_discoveries").fetchone()[0],0)
        self.assertEqual(self.prepare()["selected"],[])

    def test_restricted_stops_without_retry(self):
        provider=FakeProvider([credits(103)],[pilot.ProviderFailure("source_restricted","http_429")])
        result=self.runpilot(provider)
        self.assertEqual(result,{"attempted":1,"stop":"http_429"})
        self.assertEqual(len(provider.queries),1)
        self.assertEqual(pilot.journal_rows(self.journal,self.owner,1,pilot.digest(self.last_plan))[0]["status"],"source_restricted")
        self.assertEqual([x["company_id"] for x in self.prepare()["selected"]],[2,3])

    def test_unknown_search_and_crash_preserve_attempt(self):
        provider=FakeProvider([credits(103)],[{"success":True,"data":{}}])
        self.assertEqual(self.runpilot(provider)["stop"],"search_schema_unknown")
        self.assertEqual(pilot.journal_rows(self.journal,self.owner,1,pilot.digest(self.last_plan))[0]["status"],"source_unavailable")
        provider=FakeProvider([credits(103)],[KeyboardInterrupt()])
        with self.assertRaises(KeyboardInterrupt):
            self.runpilot(provider)
        state=self.journal.execute("SELECT state FROM attempts WHERE company_id=2").fetchone()[0]
        self.assertEqual(state,"reserved")
        self.assertEqual([x["company_id"] for x in self.prepare()["selected"]],[3])

    def test_credit_delta_or_period_change_stops(self):
        provider=FakeProvider([credits(103),credits(100)],[hits()])
        self.assertEqual(self.runpilot(provider)["stop"],"credit_delta_or_period_changed")
        self.assertEqual(len(provider.queries),1)

    def test_concurrent_credit_use_stops_before_next_post(self):
        provider=FakeProvider([credits(103),credits(101),credits(100)],[hits()])
        self.assertEqual(self.runpilot(provider)["stop"],"concurrent_credit_change")
        self.assertEqual(len(provider.queries),1)

    def test_existing_process_lock_blocks_all_provider_calls(self):
        with self.journal:
            self.journal.execute("INSERT INTO pilot_lock VALUES(1,'existing')")
        provider=FakeProvider([],[])
        with self.assertRaises(sqlite3.IntegrityError):
            self.runpilot(provider)
        self.assertEqual(provider.credit_calls,0)
        self.assertEqual(provider.queries,[])

    def test_dryrun_cli_no_provider(self):
        args=["pilot","--db",str(self.db_path),"--owner",self.owner,"--run-id","1",
          "--limit","10","--journal",str(self.journal_path)]
        with patch("sys.argv",args),patch.object(pilot,"HttpProvider",side_effect=AssertionError("network")),contextlib.redirect_stdout(io.StringIO()) as out:
            pilot.main()
        data=json.loads(out.getvalue())
        self.assertEqual(data["mode"],"dry_run")
        self.assertEqual(data["reserve_credits"],6)
        self.assertEqual(data["selected"],3)
        self.assertEqual(pilot.attempted_inns(self.journal,self.owner),[])

    def test_new_output_no_overwrite(self):
        p=self.root/"manifest.json"
        pilot.write_new_json(p,[])
        with self.assertRaises(FileExistsError):
            pilot.write_new_json(p,[{}])

    def test_http_request_shape_mock_only(self):
        class Response:
            status_code=200
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def iter_content(self,chunk_size):
                yield b'{"success":true,"data":{"web":[]}}'
        with patch("requests.request",return_value=Response()) as transport:
            result=pilot.HttpProvider("synthetic-key-not-secret").search("synthetic corporation")
        self.assertEqual(result["data"]["web"],[])
        call=transport.call_args
        self.assertEqual(call.args,("POST","https://api.firecrawl.dev/v2/search"))
        self.assertEqual(call.kwargs["json"],{"query":"synthetic corporation","sources":["web"],"limit":10,"domainTools":False})
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertTrue(call.kwargs["stream"])


if __name__=="__main__":
    unittest.main()
