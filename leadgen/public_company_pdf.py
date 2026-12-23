
"""Operator-reviewed first-party PDF metadata. Card GET only reads approved local snapshots.
No person fields, PDF text, or AI egress. Extraction is a candidate until visual page review."""
from __future__ import annotations
import argparse, base64, hashlib, io, json, os, re, subprocess, sys, tempfile, time
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit, urljoin
from html.parser import HTMLParser
import http.client, ipaddress, queue, socket, ssl, threading

AGENT="LeadSignalCorporatePdf"
MAX_PDF=2*1024*1024
MAX_SNAPSHOT=32*1024
MAX_PAGES=20
MAX_BODY=MAX_PDF
MAX_TEXT=100_000
MAX_REVIEW_AGE=90
MAX_SNAPSHOT_AGE=90
HOST=re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
PATH=re.compile(r"/[a-zA-Z0-9_./~-]*")
QUERY=re.compile(r"[a-zA-Z0-9_~.=&-]*")
RESTRICTED={"local","localhost","internal","test","invalid","onion","lan","home"}
KINDS={
 "requisites":("Реквизиты организации",r"(?:реквизит|карточка\s+(?:предприятия|организации)|учредительными\s+документами)"),
 "annual_report":("Годовой отчёт",r"годов(?:ой|ого)\s+отч[её]т"),
 "financial_report":("Бухгалтерская отчётность",r"бухгалтерск[а-я]+\s+(?:\(\s*финансов[а-я]+\s*\)\s*)?отч[её]тност"),
 "license":("Лицензия",r"(?<!\w)лицензи[яиюе](?!\w)"),
 "charter":("Устав",r"(?<!\w)устав(?!\w)"),
}
DISCOVERY_STATUSES={"identity_mismatch","no_eligible_links","review_required","blocked","robots_unavailable","unavailable"}
STATUSES={"candidate","found","unreadable","not_matched","blocked","unavailable","invalid_pdf","unsupported","review_required","robots_unavailable"}
REQUIRED={"inn","host","legal_name","pdf_url","identity_url","document_kind","reviewed_on"}
LEGAL_PREFIX=re.compile(r"^(?:ооо|ао|пао|зао|оао|общество с ограниченной ответственностью|публичное акционерное общество|акционерное общество|закрытое акционерное общество|открытое акционерное общество)\s+",re.I)
INN_LABEL=re.compile(r"(?<![а-яёa-z0-9])(?:инн(?:\s*/\s*кпп)?|идентификационный\s+номер\s+налогоплательщика)\s*[:№\-–—]?\s*([0-9]{10,12})(?![0-9])",re.I)
PERSONAL=re.compile(r"@|(?:телефон|мессенджер|telegram|whatsapp|адрес|паспорт|фио|снилс)",re.I)

class FetchError(Exception):
    def __init__(self, status, *, http_status=None, location=None):
        self.status = status
        self.http_status = http_status
        self.location = location


def _url(value, host):
    """Generically accept only reviewed exact host and strict ASCII HTTPS paths."""
    if not isinstance(value, str) or not 1 <= len(value) <= 600 or not value.isascii():
        raise ValueError("invalid URL")
    if any(ord(c) < 33 or ord(c) > 126 or c in "\\%" for c in value):
        raise ValueError("ambiguous URL")
    p = urlsplit(value)
    if (p.scheme != "https" or p.netloc != host or p.hostname != host or p.fragment
            or not PATH.fullmatch(p.path) or not QUERY.fullmatch(p.query)
            or "//" in p.path or any(part in (".", "..") for part in p.path.split("/"))):
        raise ValueError("unapproved URL")
    return p


def _day(value):
    if not isinstance(value, str):
        raise ValueError("missing date")
    d = date.fromisoformat(value)
    if d.isoformat() != value:
        raise ValueError("invalid date")
    return d


def _inn(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{10}", value):
        return False
    return value!="0000000000" and sum(int(a) * b for a, b in zip(value[:9], (2,4,10,3,5,9,4,6,8))) % 11 % 10 == int(value[-1])


def _resolve(host, timeout):
    """Check all public addresses; connect to a numeric sockaddr without DNS re-resolution."""
    box = queue.Queue(1)
    def task():
        try:
            box.put(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP))
        except OSError:
            box.put(None)
    threading.Thread(target=task, daemon=True).start()
    try:
        infos = box.get(timeout=max(0.01, timeout))
    except queue.Empty:
        raise FetchError("unavailable") from None
    if not infos or len(infos) > 32:
        raise FetchError("unavailable")
    result = []
    for family, kind, proto, _, addr in infos:
        if family not in (socket.AF_INET, socket.AF_INET6):
            raise FetchError("blocked")
        try:
            ip = ipaddress.ip_address(addr[0])
        except ValueError:
            raise FetchError("blocked") from None
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified or getattr(ip, "ipv4_mapped", None):
            raise FetchError("blocked")
        if family == socket.AF_INET6 and (ip.sixtofour or ip.teredo or addr[3]):
            raise FetchError("blocked")
        # Pin IPv4 only in this pilot; no IPv6/NAT64 translation ambiguity.
        if family == socket.AF_INET and len(result) < 4 and (family, kind, proto, addr) not in result:
            result.append((family, kind, proto, addr))
    if not result:
        raise FetchError("unavailable")
    return result


def _https(url, host, deadline, *, mimes, max_body, expose_http=False):
    p = _url(url, host)
    request_path = p.path + ("?" + p.query if p.query else "")
    if time.monotonic() >= deadline:
        raise FetchError("unavailable")
    addresses = _resolve(host, min(3.0, deadline - time.monotonic()))
    conn = http.client.HTTPSConnection(host, timeout=min(5, max(.01, deadline-time.monotonic())),
                                      context=ssl.create_default_context())
    # HTTPSConnection wraps this numeric connection using the original host as
    # TLS SNI and cert-validation hostname. No requests/proxy, no redirect.
    def pinned_create(_addr, timeout=None, source_address=None):
        for family, kind, proto, addr in addresses:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(min(4, left))
                sock.connect(addr)
                return sock
            except OSError:
                sock.close()
        raise OSError("no public connection")
    conn._create_connection = pinned_create
    timer = None
    resp = None
    try:
        conn.connect()
        connected_socket=conn.sock
        def shutdown():
            if connected_socket:
                try:
                    connected_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        timer = threading.Timer(max(.01, deadline-time.monotonic()), shutdown)
        timer.daemon = True
        timer.start()
        conn.request("GET", request_path, headers={"User-Agent": AGENT + "/1.0", "Accept-Encoding": "identity",
                                                   "Accept": ", ".join(sorted(mimes))})
        resp = conn.getresponse()
        if resp.status in (401, 403, 429, 451) or 300 <= resp.status < 400:
            location = resp.getheader("Location") if expose_http and 300 <= resp.status < 400 else None
            if not isinstance(location, str) or len(location) > 600 or not location.isascii():
                location = None
            raise FetchError("blocked", http_status=resp.status if expose_http else None, location=location)
        if resp.status != 200:
            raise FetchError("unavailable", http_status=resp.status if expose_http else None)
        if resp.getheader("Content-Encoding","identity").casefold() not in ("", "identity"):
            raise FetchError("invalid_pdf")
        mime = resp.getheader("Content-Type","").split(";",1)[0].strip().lower()
        if mime not in mimes:
            raise FetchError("invalid_pdf")
        length = resp.getheader("Content-Length")
        if length and (not length.isdecimal() or int(length) > max_body):
            raise FetchError("invalid_pdf")
        result = bytearray()
        while len(result) <= max_body:
            if time.monotonic() >= deadline:
                raise FetchError("unavailable")
            data = resp.read1(min(8192, max_body + 1 - len(result)))
            if not data:
                break
            result.extend(data)
        if time.monotonic() >= deadline:
            raise FetchError("unavailable")
        if len(result) > max_body:
            raise FetchError("invalid_pdf")
        if length and len(result) != int(length):
            raise FetchError("unavailable")
        return bytes(result)
    except FetchError:
        raise
    except (OSError, ssl.SSLError, http.client.HTTPException, ValueError):
        raise FetchError("unavailable") from None
    finally:
        if timer:
            timer.cancel()
        if resp:
            resp.close()
        conn.close()


def _robots_allowed(raw, path):
    """Conservative policy: obey every applicable group, longest-match within one
    group; fail closed on ambiguous encodings. Crawl-delay/rate cap respected:
    when specified, return prohibited for this two-request pilot.
    """
    if len(raw) > 65536 or b"\0" in raw:
        return False
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeError:
        return False
    groups = []
    agents, rules, paced = [], [], False
    lines=content.splitlines()
    if len(lines)>2000:
        return False
    for line in lines:
        if len(line)>1024:
            return False
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if ":" not in line:
            return False
        key, value = (x.strip() for x in line.split(":",1))
        key = key.casefold()
        if key == "user-agent":
            if rules or paced:
                groups.append((agents,rules,paced))
                agents,rules,paced = [],[],False
            agents.append(value.casefold())
        elif key in ("allow","disallow","crawl-delay","request-rate"):
            if not agents:
                return False
            if key in ("crawl-delay","request-rate"):
                paced = True
            elif value:
                rules.append((key,value))
    if agents:
        groups.append((agents,rules,paced))
    for agents,rules,paced in groups:
        if not any(a == "*" or (a and a in AGENT.casefold()) for a in agents):
            continue
        if paced:
            return False
        matches = []
        for key, pattern in rules:
            if (not pattern.isascii() or "%" in pattern or not pattern.startswith("/")
                    or len(pattern)>512 or pattern.count("*")>5):
                return False
            anchored = pattern.endswith("$")
            body = pattern[:-1] if anchored else pattern
            expr = "^" + re.escape(body).replace(r"\*", ".*") + ("$" if anchored else "")
            if re.search(expr,path):
                matches.append((len(body.replace("*","")), key == "allow"))
        if matches and not any(allow for length,allow in matches if length == max(x[0] for x in matches)):
            return False
    return True




def name_norm(value):
    return " ".join(re.sub(r"[«»\"“”„‘’]", "", value).casefold().replace("ё","е").split())

def reviewed(review,today):
    if type(review) is not dict or set(review)!=REQUIRED or not _inn(review.get("inn")):
        raise ValueError("review requires exact corporate identity")
    host=review["host"]
    if (type(host) is not str or len(host)>253 or not HOST.fullmatch(host)
        or host.rsplit(".",1)[-1] in RESTRICTED or not re.search(r"[a-z]",host.rsplit(".",1)[-1])):
        raise ValueError("invalid host")
    for key in ("pdf_url","identity_url"):
        p=_url(review[key],host)
        if p.query: raise ValueError("no query in PDF pilot")
    if review["identity_url"]==review["pdf_url"] or not urlsplit(review["pdf_url"]).path.lower().endswith(".pdf"):
        raise ValueError("invalid reviewed PDF URL")
    name=review["legal_name"]
    if (type(name) is not str or not re.fullmatch(r"[а-яёА-ЯЁa-zA-Z0-9 «»\"“”&().,\-–—]{5,160}",name)
        or not LEGAL_PREFIX.search(name) or PERSONAL.search(name)):
        raise ValueError("invalid legal entity name")
    if review["document_kind"] not in KINDS: raise ValueError("unknown document type")
    d=_day(review["reviewed_on"])
    if not 0 <= (today-d).days <= MAX_REVIEW_AGE: raise ValueError("expired review")
    return review

def source_facts(text, review):
    """No arbitrary extracted string is ever stored: only reviewed identity and fixed typed values."""
    text=" ".join(text.split())
    if not text or len(text)>MAX_TEXT: return None
    ids=INN_LABEL.findall(text)
    if not ids or any(x!=review["inn"] for x in ids):
        return None
    # Match exact normalized legal name on the same extracted page, not a brand substring.
    name=name_norm(review["legal_name"])
    if not re.search(r"(?<![\w-])"+re.escape(name)+r"(?![\w-])",name_norm(text)):
        return None
    kind=review["document_kind"]
    if not re.search(KINDS[kind][1],text,re.I): return None
    facts={}
    for key,pattern in (
        ("registration_date",r"дата\s+(?:государственной\s+)?регистрации\s*[:№]?\s*(\d{2}\.\s*\d{2}\.\s*\d{4})"),
        ("document_date",r"дата\s+(?:документа|составления\s+документа)\s*[:№]?\s*(\d{2}\.\s*\d{2}\.\s*\d{4})"),
        ("okved",r"код\s+оквэд\s*[:№]?\s*(\d{2}\.\d{1,2}(?:\.\d{1,2})?)(?![\d.])"),
        ("ogrn",r"(?<!\w)огрн\s*[:№\-–—]?\s*(\d{13})(?!\d)"),
    ):
        vals=set(re.findall(pattern,text,re.I))
        if len(vals)!=1: continue
        v=vals.pop()
        if key.endswith("_date"):
            try:
                dd,mm,yyyy=map(int,v.replace(" ","").split("."))
                d=date(yyyy,mm,dd)
                if d>date.today() or d.year<1900: continue
                v=d.isoformat()
            except ValueError: continue
        if key=="ogrn" and int(v[:12])%11%10!=int(v[-1]): continue
        facts[key]=v
    # An explicitly dated extract from the licensing register records its as-of
    # date, NOT an assertion that the license remains valid now.
    if kind=="license":
        raw_dates=set(re.findall(r"выписка\s+из\s+реестра\s+лицензий\s+по\s+состоянию\s+на\s+(?:[0-2]\d:[0-5]\d\s+)?(\d{2}\.\d{2}\.\d{4})(?!\d)",text,re.I))
        if len(raw_dates)==1:
            try:
                dd,mm,yyyy=map(int,raw_dates.pop().split("."));d=date(yyyy,mm,dd)
                if 1900<=d.year and d<=date.today():
                    if "document_date" in facts and facts["document_date"]!=d.isoformat():facts.pop("document_date")
                    else:facts["document_date"]=d.isoformat()
            except ValueError:pass
        elif len(raw_dates)>1:facts.pop("document_date",None)
    return facts

def _page_visible(page):
    # Reject known hidden/clipped text modes, optional-content objects/marked
    # content, annotations and Form XObjects. Remaining appearance is not proof
    # of visible text; promotion additionally requires visual review of exact hash/page.
    try:
        if "/Annots" in page and page["/Annots"]: return False
        resources=page.get("/Resources")
        if resources:
            resources=resources.get_object()
            if "/Properties" in resources: return False
            xo=resources.get("/XObject")
            if xo:
                for v in xo.get_object().values():
                    ob=v.get_object()
                    if str(ob.get("/Subtype"))!="/Image": return False
                    if "/OC" in ob: return False
        stream=page.get_contents()
        if stream is None: return True
        for operands,op in stream.operations:
            if op==b"Tr" and (not operands or int(operands[0]) not in (0,1,2)): return False
            if op==b"BDC" and operands and str(operands[0])=="/OC": return False
        return True
    except Exception: return False

def _parse_worker(data, review):
    if not data.startswith(b"%PDF-") or len(data)>MAX_PDF: return {"status":"invalid_pdf","items":[]}
    try:
        import pypdf
        if pypdf.__version__!="7.4.2": return {"status":"unsupported","items":[]}
        rd=pypdf.PdfReader(io.BytesIO(data),strict=True)
        if rd.is_encrypted: return {"status":"unsupported","items":[]}
        root=rd.trailer["/Root"].get_object()
        if "/OCProperties" in root or "/AcroForm" in root: return {"status":"unsupported","items":[]}
        if not 1<=len(rd.pages)<=MAX_PAGES: return {"status":"unsupported","items":[]}
        items=[]; total=0; skipped=False
        for i,p in enumerate(rd.pages,1):
            if not _page_visible(p): skipped=True; continue
            t=p.extract_text() or ""
            total+=len(t)
            if total>MAX_TEXT: return {"status":"unsupported","items":[]}
            f=source_facts(t,review)
            if f is not None: items.append({"page":i,"facts":f})
        if items: return {"status":"candidate","items":items[:5]}
        if total<25: return {"status":"unreadable","items":[]}
        return {"status":"unsupported" if skipped else "not_matched","items":[]}
    except Exception:
        return {"status":"unreadable","items":[]}

def isolated_parse(data, review, worker_root=None):
    if len(data)>MAX_PDF or not data.startswith(b"%PDF-"): return {"status":"invalid_pdf","items":[]}
    # Python -I prohibits ambient paths; optional admin-managed wheel directory
    # is explicit and never derived from user/company data.
    lib=worker_root or os.environ.get("LEADSIGNAL_PDF_PYPDF_DIR")
    if lib and (not Path(lib).is_absolute() or not Path(lib).is_dir()): return {"status":"unsupported","items":[]}
    script=str(Path(__file__).resolve())
    args=[sys.executable,"-I","-B",script,"--worker"]
    if lib: args += ["--pypdf-dir",str(lib)]
    src=json.dumps({"review":review,"body":base64.b64encode(data).decode("ascii")}).encode()
    try:
        proc=subprocess.run(args,input=src,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=12,check=False,
             env={"SYSTEMROOT":os.environ.get("SYSTEMROOT",""),"PATH":os.defpath,"LANG":"C.UTF-8"})
        if proc.returncode or len(proc.stdout)>MAX_SNAPSHOT: return {"status":"unreadable","items":[]}
        result=json.loads(proc.stdout)
        if type(result) is not dict or set(result)!={"status","items"} or result["status"] not in STATUSES: raise ValueError
        return result
    except (OSError,ValueError,subprocess.TimeoutExpired): return {"status":"unreadable","items":[]}

def _worker(lib):
    # Linux deployment: no fork/exec, limited addresses, descriptors, CPU/file
    # size. On Windows only wall-time bound is available for the test canary.
    if sys.platform.startswith("linux"):
        import resource
        for key,value in ((resource.RLIMIT_AS,384*1024*1024),(resource.RLIMIT_CPU,8),
                 (resource.RLIMIT_FSIZE,MAX_SNAPSHOT),(resource.RLIMIT_NOFILE,32),(resource.RLIMIT_NPROC,0)):
            resource.setrlimit(key,(value,value))
    if lib: sys.path.insert(0,lib)
    req=json.loads(sys.stdin.buffer.read(3*MAX_PDF))
    review=reviewed(req["review"],date.today())
    body=base64.b64decode(req["body"],validate=True)
    print(json.dumps(_parse_worker(body,review),ensure_ascii=True))

def collect(review, today=None, parser=isolated_parse):
    today=today or date.today()
    review=reviewed(review,today)
    result={"review":review,"checked_on":today.isoformat(),"status":"unavailable","sha256":None,"items":[],"approved_pages":[]}
    try:
        deadline=time.monotonic()+22
        try:
            robots=_https("https://"+review["host"]+"/robots.txt",review["host"],deadline,mimes={"text/plain"},max_body=65536)
        except FetchError as ex:
            result["status"]="blocked" if ex.status=="blocked" else "robots_unavailable";return result
        request_path=urlsplit(review["pdf_url"]).path
        if not _robots_allowed(robots,request_path):
            result["status"]="blocked";return result
        data=_https(review["pdf_url"],review["host"],deadline,mimes={"application/pdf","application/octet-stream"},max_body=MAX_PDF)
        result["sha256"]=hashlib.sha256(data).hexdigest()
        parsed=parser(data,review)
        result["status"],result["items"]=parsed["status"],parsed["items"]
        return result
    except FetchError as ex:
        result["status"]=ex.status if ex.status in STATUSES else "invalid_pdf"
        return result

def _clean_item(item, today):
    if type(item) is not dict or set(item)!={"page","facts"} or type(item["page"]) is not int or not 1<=item["page"]<=MAX_PAGES:
        raise ValueError("invalid item")
    facts=item["facts"]
    if type(facts) is not dict or set(facts)-{"document_date","registration_date","ogrn","okved"}:raise ValueError("unknown fact")
    for key,v in facts.items():
        if type(v) is not str: raise ValueError("invalid fact")
        if key.endswith("_date"):
            d=_day(v)
            if not 1900<=d.year or d>today: raise ValueError("invalid date")
        elif key=="ogrn":
            if not re.fullmatch(r"\d{13}",v) or int(v[:12])%11%10!=int(v[-1]):raise ValueError("invalid ogrn")
        elif key=="okved" and not re.fullmatch(r"\d{2}\.\d{1,2}(?:\.\d{1,2})?",v):raise ValueError("invalid okved")
    return {"page":item["page"],"facts":facts}

def validate_snapshot(data,today):
    keys={"review","checked_on","status","sha256","items","approved_pages"}
    if type(data) is not dict or set(data)!=keys: raise ValueError("bad snapshot")
    review=reviewed(data["review"],today)
    checked=_day(data["checked_on"])
    if not 0 <= (today-checked).days <= MAX_SNAPSHOT_AGE: raise ValueError("stale snapshot")
    if data["status"] not in STATUSES: raise ValueError("bad status")
    if data["sha256"] is not None and (type(data["sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}",data["sha256"])):raise ValueError("bad digest")
    if type(data["items"]) is not list or len(data["items"])>5: raise ValueError("invalid items")
    items=[_clean_item(i,today) for i in data["items"]]
    if len({i["page"] for i in items})!=len(items): raise ValueError("duplicate pages")
    if bool(items)!=(data["status"] in ("candidate","found")) or (items and data["sha256"] is None):raise ValueError("bad status")
    approved=data["approved_pages"]
    if (type(approved) is not list or len(approved)>5 or any(type(p) is not int for p in approved)
        or len(set(approved))!=len(approved) or (data["status"]=="found")!=bool(approved)
        or (approved and set(approved)!={i["page"] for i in items})): raise ValueError("invalid review")
    return data

def approve(candidate,sha,pages,today=None):
    """Operator separately verifies visible document bytes by SHA and every candidate field on these pages."""
    today=today or date.today()
    data=validate_snapshot(candidate,today)
    if data["status"]!="candidate" or data["sha256"]!=sha or set(pages)!={i["page"] for i in data["items"]}:
        raise ValueError("visual review must match all extracted evidence")
    return validate_snapshot({**data,"status":"found","approved_pages":sorted(pages)},today)

def projection(inn,raw_host,confirmed,legal_name,root=None,today=None):
    blank={"status":"not_checked","documents":[]}
    if type(confirmed) is not int or confirmed!=1 or not _inn(inn) or type(raw_host) is not str or type(legal_name) is not str:
        return blank
    folder=root if root is not None else os.environ.get("LEADSIGNAL_PUBLIC_PDF_DIR")
    if not folder: return dict(blank,status="not_configured")
    today=today or date.today()
    try:
        p=Path(folder)/f"{inn}.json"
        if not p.is_file():return discovery_projection(folder,inn,raw_host,legal_name,today)
        with p.open("rb") as f:raw=f.read(MAX_SNAPSHOT+1)
        if len(raw)>MAX_SNAPSHOT:raise ValueError("oversized")
        data=validate_snapshot(json.loads(raw),today)
        review=data["review"]
        if review["inn"]!=inn or review["host"]!=raw_host or name_norm(review["legal_name"])!=name_norm(legal_name):return blank
        if data["status"]=="candidate":return dict(blank,status="review_required")
        if data["status"]!="found":return dict(blank,status=data["status"],checked_on=data["checked_on"])
        return dict(status="found",checked_on=data["checked_on"],documents=[dict(
            page=i["page"],document_type=KINDS[review["document_kind"]][0],
            source=review["pdf_url"],sha256=data["sha256"],legal_name=review["legal_name"],
            inn=inn,**i["facts"]) for i in data["items"]])
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return dict(blank,status="invalid_snapshot")

def save(snapshot,folder):
    validate_snapshot(snapshot,date.today())
    folder=Path(folder)
    if not folder.is_dir():raise ValueError("operator directory must already exist")
    data=json.dumps(snapshot,ensure_ascii=False,indent=2).encode()
    if len(data)>MAX_SNAPSHOT:raise ValueError("snapshot too large")
    with tempfile.NamedTemporaryFile(dir=folder,suffix=".temp",delete=False) as f:
        f.write(data);tmp=Path(f.name)
    try:os.replace(tmp,folder/(snapshot["review"]["inn"]+".json"))
    finally:
        if tmp.exists():tmp.unlink()

class _Anchors(HTMLParser):
    VOID={"area","base","br","col","embed","hr","img","input","link","meta","param","source","track","wbr"}
    def __init__(self):
        super().__init__(convert_charrefs=True); self.links=[]; self.text=[]; self.stack=[]
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        style=attrs.get("style","") or ""
        hidden=tag in ("script","style","template","noscript") or "hidden" in attrs or attrs.get("aria-hidden")=="true" or bool(re.search(r"display\s*:\s*none|visibility\s*:\s*hidden",style,re.I))
        suppressed=hidden or any(v for _,v in self.stack)
        if not suppressed and tag=="a" and len(self.links)<100:
            href=attrs.get("href")
            if href:self.links.append(href)
        if tag not in self.VOID:
            if len(self.stack)>256:raise ValueError("nesting limit")
            self.stack.append((tag,hidden))
    def handle_startendtag(self,tag,attrs):
        self.handle_starttag(tag,attrs)
        if tag not in self.VOID:self.handle_endtag(tag)
    def handle_endtag(self,tag):
        if self.stack and self.stack[-1][0]==tag:self.stack.pop()
        elif tag in [n for n,_ in self.stack]:
            # Don't guess on a malformed hidden subtree.
            raise ValueError("unbalanced HTML")
    def handle_data(self,data):
        if not any(v for _,v in self.stack) and len(self.text)<5000:self.text.append(data)

def discover_review(review,today=None):
    today=today or date.today()
    if type(review) is not dict or set(review)!={"inn","host","legal_name","page_url","reviewed_on"}:
        raise ValueError("reviewed page only")
    checked=dict(inn=review["inn"],host=review["host"],legal_name=review["legal_name"],
        pdf_url="https://"+review["host"]+"/not-for-download-placeholder.pdf",
        identity_url=review["page_url"],document_kind="requisites",reviewed_on=review["reviewed_on"])
    reviewed(checked,today)
    return review

def _identity_norm(value):
    # Only deterministic expansions of the exact organizational form, not
    # aliases, brand similarity or dropping the legal prefix.
    v=name_norm(value)
    for full,abbr in (("общество с ограниченной ответственностью","ооо"),
        ("публичное акционерное общество","пао"),
        ("закрытое акционерное общество","зао"),
        ("открытое акционерное общество","оао"),("акционерное общество","ао")):
        v=re.sub(r"(?<!\w)"+re.escape(full)+r"(?!\w)",abbr,v)
    return v

def _discover_analysis(html,review):
    parser=_Anchors();parser.feed(html)
    visible=" ".join(parser.text)
    name=_identity_norm(review["legal_name"])
    # Require the exact name and all labeled INNs on the reviewed page to
    # refer to the same legal entity. No broad name matching.
    if not re.search(r"(?<![\w-])"+re.escape(name)+r"(?![\w-])",_identity_norm(visible)):
        return {"status":"identity_mismatch","urls":[]}
    ids=INN_LABEL.findall(" ".join(visible.split()))
    if review["inn"] not in ids or any(i!=review["inn"] for i in ids):
        return {"status":"identity_mismatch","urls":[]}
    results=[]
    for href in parser.links:
        try:
            if not isinstance(href,str) or not href.isascii() or any(ch in href for ch in ("\\","%","#","?")):
                continue
            if any(part in (".","..") for part in urlsplit(href).path.split("/")):continue
            u=urljoin(review["page_url"],href)
            p=_url(u,review["host"])
            if not p.query and p.path.lower().endswith(".pdf") and u not in results:results.append(u)
        except ValueError:continue
        if len(results)>=10:break
    return {"status":"review_required" if results else "no_eligible_links","urls":results}

def discover_links(html,review):
    return _discover_analysis(html,review)["urls"]

def discover(review):
    review=discover_review(review);deadline=time.monotonic()+22
    try:
        try:
            robots=_https("https://"+review["host"]+"/robots.txt",review["host"],deadline,mimes={"text/plain"},max_body=65536)
        except FetchError as ex:return {"status":"blocked" if ex.status=="blocked" else "robots_unavailable","urls":[]}
        if not _robots_allowed(robots,urlsplit(review["page_url"]).path):return {"status":"blocked","urls":[]}
        raw=_https(review["page_url"],review["host"],deadline,mimes={"text/html","application/xhtml+xml"},max_body=512*1024)
        html=raw.decode("utf-8-sig")
        return _discover_analysis(html,review)
    except FetchError as ex:return {"status":"blocked" if ex.status=="blocked" else "unavailable","urls":[]}
    except (UnicodeError,ValueError):return {"status":"unavailable","urls":[]}

def validate_discovery(snapshot,today):
    if type(snapshot) is not dict or set(snapshot)!={"discovery","checked_on","status","eligible_count"}:
        raise ValueError("bad discovery snapshot")
    checked=_day(snapshot["checked_on"])
    if not 0 <= (today-checked).days <= MAX_SNAPSHOT_AGE:raise ValueError("stale discovery")
    review=discover_review(snapshot["discovery"],today)
    if _day(review["reviewed_on"])>checked:raise ValueError("review later than check")
    count=snapshot["eligible_count"]
    status=snapshot["status"]
    if status not in DISCOVERY_STATUSES or type(count) is not int or not 0<=count<=10 or bool(count)!=(status=="review_required"):
        raise ValueError("invalid discovery status")
    return snapshot

def discovery_snapshot(review,result,today=None):
    today=today or date.today()
    review=discover_review(review,today)
    if type(result) is not dict or set(result)!={"status","urls"} or type(result["urls"]) is not list:
        raise ValueError("invalid discovery result")
    for u in result["urls"]:
        p=_url(u,review["host"])
        if p.query or not p.path.lower().endswith(".pdf"):raise ValueError("unapproved candidate")
    if len(set(result["urls"]))!=len(result["urls"]):raise ValueError("duplicate candidates")
    return validate_discovery({"discovery":review,"checked_on":today.isoformat(),"status":result["status"],"eligible_count":len(result["urls"])},today)

def save_discovery(snapshot,folder):
    validate_discovery(snapshot,date.today())
    folder=Path(folder)
    if not folder.is_dir():raise ValueError("operator directory must already exist")
    data=json.dumps(snapshot,ensure_ascii=False,indent=2).encode()
    if len(data)>MAX_SNAPSHOT:raise ValueError("snapshot too large")
    with tempfile.NamedTemporaryFile(dir=folder,suffix=".temp",delete=False) as f:
        f.write(data);tmp=Path(f.name)
    try:os.replace(tmp,folder/(snapshot["discovery"]["inn"]+".discovery.json"))
    finally:
        if tmp.exists():tmp.unlink()

def discovery_projection(folder,inn,raw_host,legal_name,today):
    blank={"status":"not_checked","documents":[]}
    try:
        p=Path(folder)/(inn+".discovery.json")
        if not p.is_file():return blank
        with p.open("rb") as f:raw=f.read(MAX_SNAPSHOT+1)
        if len(raw)>MAX_SNAPSHOT:raise ValueError("oversized")
        data=json.loads(raw)
        checked=_day(data["checked_on"])
        # Validate structure and original review, then distinguish stale from invalid.
        validate_discovery(data,checked)
        review=data["discovery"]
        if review["inn"]!=inn or review["host"]!=raw_host or name_norm(review["legal_name"])!=name_norm(legal_name):return blank
        if checked>today:raise ValueError("future snapshot")
        if (today-checked).days>MAX_SNAPSHOT_AGE or (today-_day(review["reviewed_on"])).days>MAX_REVIEW_AGE:
            return dict(blank,status="stale_snapshot")
        status=data["status"]
        result=dict(blank,status=status,checked_on=data["checked_on"])
        if status in ("no_eligible_links","review_required"):
            result.update(checked_page=review["page_url"],eligible_count=data["eligible_count"])
        return result
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return dict(blank,status="invalid_snapshot")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--worker",action="store_true");parser.add_argument("--pypdf-dir")
    parser.add_argument("--review",type=Path);parser.add_argument("--candidate",type=Path);parser.add_argument("--discover-reviewed-page",type=Path)
    parser.add_argument("--approve-sha");parser.add_argument("--approve-pages",type=int,nargs="+")
    parser.add_argument("--output-dir",type=Path)
    args=parser.parse_args()
    if args.worker:return _worker(args.pypdf_dir)
    def read(path):
        with path.open("rb") as f: raw=f.read(MAX_SNAPSHOT+1)
        if len(raw)>MAX_SNAPSHOT:raise ValueError("manifest too large")
        return json.loads(raw)
    if args.discover_reviewed_page:
        review=read(args.discover_reviewed_page);result=discover(review)
        if args.output_dir:save_discovery(discovery_snapshot(review,result),args.output_dir)
        print(json.dumps(result));return
    if args.review and not args.candidate:result=collect(read(args.review))
    elif args.candidate and args.approve_sha and args.approve_pages:
        result=approve(read(args.candidate),args.approve_sha,args.approve_pages)
    else:parser.error("explicit review or visual approval required")
    if args.output_dir:save(result,args.output_dir)
    print(json.dumps({"status":result["status"],"items":len(result["items"]),"checked_on":result["checked_on"]}))

if __name__=="__main__":main()
