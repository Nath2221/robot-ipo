import datetime as dt, hashlib, json, math, os, re, sys, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

TODAY = dt.date.today()
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36",
      "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}

def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30).read()

def iso(v):
    s = str(v).replace(".", "").strip()[:12].strip()
    for f in ("%m/%d/%Y", "%Y-%m-%d", "%b %d, %Y"):
        try: return dt.datetime.strptime(s, f).date().isoformat()
        except ValueError: pass
    return ""

def item(ex, code, name, date, price="", status=None):
    status = status or ("Coté" if date and date <= TODAY.isoformat() else "À venir")
    return dict(id=f"{ex}:{code or name}", exchange=ex, ticker=code, name=name, date=date, price=price, status=status)

def us():
    out = []
    months = {(TODAY + dt.timedelta(d)).strftime("%Y-%m") for d in (-30, 0, 30)}
    for m in sorted(months):
        d = json.loads(get(f"https://api.nasdaq.com/api/ipo/calendar?date={m}"))["data"] or {}
        groups = [((d.get("priced") or {}).get("rows"), "pricedDate", "Coté"),
                  (((d.get("upcoming") or {}).get("upcomingTable") or {}).get("rows"), "expectedPriceDate", "À venir"),
                  ((d.get("filed") or {}).get("rows"), "filedDate", "Dossier déposé")]
        for rows, key, status in groups:
            for r in rows or []:
                place = (r.get("proposedExchange") or "").upper()
                ex = "NYSE" if "NYSE" in place else "NASDAQ" if "NASDAQ" in place else "US"
                out.append(item(ex, r.get("proposedTickerSymbol") or "", r["companyName"],
                                iso(r.get(key)), r.get("proposedSharePrice") or "", status))
    return out

def china():
    import akshare as ak
    out = []
    for r in ak.stock_xgsglb_em(symbol="全部股票").to_dict("records"):
        code = str(r["股票代码"])
        ex = "SSE" if code[0] == "6" else "SZSE" if code[0] in "03" else None
        date = iso(r.get("上市日期"))
        ref = date or iso(r.get("申购日期"))
        if ex and ref >= (TODAY - dt.timedelta(60)).isoformat():
            p = r.get("发行价格")
            price = "" if p is None or (isinstance(p, float) and math.isnan(p)) else f"{p} CNY"
            out.append(item(ex, code, str(r["股票简称"]), date, price, None if date else "À venir"))
    return out

def jpx_rows(rows):
    out = []
    for c in rows:
        c = [str(x).strip() for x in c]
        if len(c) > 2 and iso(c[0]) and re.fullmatch(r"\d{3}[0-9A-Z]", c[2]):
            out.append(item("JPX", c[2], c[1].strip(" *"), iso(c[0])))
    return out

def jpx():
    import io, pandas as pd
    html = get("https://www.jpx.co.jp/english/listing/stocks/new/index.html").decode("utf-8")
    return [x for t in pd.read_html(io.StringIO(html)) for x in jpx_rows(t.values.tolist())]

# shortcut: ces 4 places n'ont que des alertes presse (pas de fiche) ; brancher une API payante pour du structuré
QUERIES = {"ENX": '"Euronext" (IPO OR listing debut)', "LSE": '"London Stock Exchange" IPO',
           "XETRA": '("Frankfurt Stock Exchange" OR Xetra) IPO', "KRX": '(KOSPI OR KOSDAQ) IPO'}

def news():
    out = []
    for ex, q in QUERIES.items():
        url = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q=" + urllib.parse.quote(q + " when:3d")
        for n in ET.fromstring(get(url)).findall(".//item")[:8]:
            link = n.findtext("link")
            date = dt.datetime.strptime(n.findtext("pubDate")[5:16], "%d %b %Y").date().isoformat()
            x = item(ex, hashlib.md5(link.encode()).hexdigest()[:10], n.findtext("title"), date, status="Presse")
            out.append({**x, "ticker": "", "url": link})
    return out

SUFFIX = {"NYSE": "", "NASDAQ": "", "US": "", "SSE": ".SS", "SZSE": ".SZ", "JPX": ".T"}
FIELDS = ("currentPrice currency marketCap dividendRate dividendYield totalRevenue revenueGrowth earningsGrowth "
          "forwardPE targetMeanPrice recommendationKey sector industry country website longBusinessSummary").split()

def fiche(x):
    import yfinance as yf
    info = yf.Ticker(x["ticker"] + SUFFIX[x["exchange"]]).info
    return {k: info[k] for k in FIELDS if info.get(k) not in (None, "")}

def notify(new):
    # accepte aussi "ntfy.sh/nom" et les espaces copiés par erreur
    topic = os.environ.get("NTFY_TOPIC", "").strip().rstrip("/").split("/")[-1]
    if not re.fullmatch(r"[-_A-Za-z0-9]{1,64}", topic):
        raise ValueError("secret NTFY_TOPIC " + ("invalide (lettres sans accent, chiffres, - ou _, 64 max)" if topic else "vide ou absent"))
    lines = [f"{x['exchange']} | {x['status']} | {x['name']} {x['date']}" for x in new[:15]]
    if len(new) > 15: lines.append(f"+ {len(new) - 15} autres sur le dashboard")
    body = {"topic": topic, "title": f"{len(new)} nouveauté(s) IPO", "message": "\n".join(lines)[:3500]}
    if os.environ.get("DASHBOARD_URL"): body["click"] = os.environ["DASHBOARD_URL"]
    urllib.request.urlopen(urllib.request.Request("https://ntfy.sh", json.dumps(body).encode()), timeout=30)

def main():
    try: old = json.load(open("data.json", encoding="utf-8"))
    except FileNotFoundError: old = {"items": [], "seen": []}
    items = {x["id"]: x for x in old["items"]}
    sources, found = {}, []
    for label, fn in (("USA", us), ("Chine", china), ("Japon", jpx), ("Presse", news)):
        try:
            res = fn(); found += res; sources[label] = f"{len(res)} résultats"
        except Exception as e:
            sources[label] = f"ERREUR : {type(e).__name__}"; print(label, e)
    for x in found:
        items[x["id"]] = {**items.get(x["id"], {}), **x}
    ordered = sorted(items.values(), key=lambda x: x["date"], reverse=True)[:1000]
    for x in [x for x in ordered if x["ticker"] and x["status"] != "Dossier déposé"][:60]:
        try: x["fiche"] = fiche(x) or x.get("fiche", {})
        except Exception as e: print("fiche", x["id"], e)
    seen = set(old["seen"])
    new = [x for x in ordered if f"{x['id']}|{x['status']}" not in seen]
    try:
        if new: notify(new)
        seen |= {f"{x['id']}|{x['status']}" for x in ordered}
    except Exception as e:  # rien n'est marqué comme vu : l'envoi sera retenté
        detail = e.read().decode()[:200] if hasattr(e, "read") else str(e)
        sources["Notification"] = f"ERREUR : {detail}"
        print("::error::Notification :", detail)
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(dict(updated=dt.datetime.now(dt.timezone.utc).isoformat(), sources=sources,
                       items=ordered, seen=sorted(seen)), f, ensure_ascii=False, indent=1, default=str)

if __name__ == "__main__":
    if "--test" in sys.argv:
        r = jpx_rows([["Dec. 23, 2026 (Nov. 19, 2026)", "Test Co. **", "483A"], ["Growth", "-", "-"]])
        assert len(r) == 1 and r[0]["date"] == "2026-12-23" and r[0]["name"] == "Test Co."
        assert iso("12/05/2026") == "2026-12-05" and iso("nan") == ""
        print("OK")
    else:
        main()
