#!/usr/bin/env python3
"""Westora Supply Co. - daily SAM.gov scan for simple product bids.

Run:  python3 gov_bids.py   ->  demos/gov-bids/index.html  (+ gov_bids_cache.json)

Pulls every active federal solicitation from SAM.gov's public search,
keeps product buys (numeric PSC) that a new small business can bid on,
drops red flags (approved-source parts, installs, fabrication, special set-asides),
and builds a static, searchable page.
"""
import html, json, re, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import os
HERE = Path(__file__).parent
OUT = Path(os.environ.get("GOV_BIDS_OUT", HERE / "demos" / "gov-bids" / "index.html"))
CACHE = Path(os.environ.get("GOV_BIDS_CACHE", HERE / "gov_bids_cache.json"))
SEARCH = ("https://sam.gov/api/prod/sgs/v1/search/?index=opp&page={p}&mode=search"
          "&sort=-modifiedDate&size=100&mfe=true&is_active=true&notice_type=o,k")
DETAIL = "https://sam.gov/api/prod/opps/v2/opportunities/{id}"
UA = {"User-Agent": "gov-bids-scan/1.0", "accept": "application/hal+json"}

# Set-asides a new, non-certified small business can't bid on
BLOCKED_SA = re.compile(r"SDVOSB|HZ|8A|WOSB|EDWOSB|VSA|VSS|ISBEE|IEE|RSB", re.I)
# Signals the buy isn't simple drop-ship resale
RED = re.compile(r"approved source|source control|\bQPL\b|qualified products list|first article|"
                 r"ISO ?9001|AS9100|critical safety item|NAVSEA DWG|install|on-?site|fabricat|"
                 r"sole source|brand name only|technical data package|reverse engineer|"
                 r"maintenance service|repair service", re.I)
# Product families that suit resale (2-digit PSC groups)
OK_PSC = set("23 24 25 26 34 35 36 37 38 39 40 41 42 43 45 47 49 51 52 53 54 56 58 59 61 62 63 "
             "65 66 67 68 70 71 72 73 74 75 79 80 81 83 84 85 87 99".split())
# Buyers whose RFQs are mostly military spare parts
PARTS_BUYER = re.compile(r"^DLA|NAVSUP WEAPON", re.I)
GOOD = [("Brand name or equal", re.compile(r"brand name or equal|or equal", re.I)),
        ("FOB destination", re.compile(r"FOB destination", re.I)),
        ("Commercial item", re.compile(r"commercial (item|product)s?|part 12", re.I)),
        ("GSA Instaquote", re.compile(r"instaquote|GSA/FAS/GSS", re.I))]


def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return json.load(r)
        except Exception:
            time.sleep(2 * (i + 1))
    return None


def strip(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def detail(x):
    j = get(DETAIL.format(id=x["_id"])) or {}
    d = j.get("data2") or {}
    org = (x.get("organizationHierarchy") or [{}])[-1].get("name", "")
    popd = d.get("placeOfPerformance") or {}
    pop = popd.get("state") or {}
    poc = (d.get("pointOfContact") or [{}])[0] or {}
    return {
        "v": 2, "city": (popd.get("city") or {}).get("name", ""),
        "contact": poc.get("email") or "", "contact_name": poc.get("fullName") or "",
        "id": x["_id"], "title": x.get("title", ""), "due": x.get("responseDate", ""),
        "sol": (d.get("solicitationNumber") or x.get("solicitationNumber") or "").strip(),
        "psc": d.get("classificationCode") or "", "sa": (d.get("solicitation") or {}).get("setAside") or "",
        "org": org, "state": pop.get("code", ""),
        "desc": strip(" ".join(b.get("body", "") for b in j.get("description") or []))[:4000],
        "ok": bool(j),
    }


def main():
    now = datetime.now(timezone.utc).isoformat()
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}

    results = []
    with ThreadPoolExecutor(8) as ex:
        for j in ex.map(lambda p: get(SEARCH.format(p=p)), range(100)):
            results += ((j or {}).get("_embedded") or {}).get("results") or []
    live = {x["_id"]: x for x in results if (x.get("responseDate") or "") >= now[:19]}
    print(f"active: {len(results)}  still open: {len(live)}", file=sys.stderr)

    todo = [x for i, x in live.items() if i not in cache or not cache[i].get("ok") or cache[i].get("v") != 2]
    print(f"fetching details for {len(todo)} new", file=sys.stderr)
    with ThreadPoolExecutor(12) as ex:
        for d in ex.map(detail, todo):
            d["first_seen"] = cache.get(d["id"], {}).get("first_seen", now[:10])
            cache[d["id"]] = d
    for i in list(cache):  # drop closed ones
        if i not in live:
            del cache[i]
    for i, x in live.items():  # deadlines can move with amendments
        cache[i]["due"] = x.get("responseDate", cache[i]["due"])
    CACHE.write_text(json.dumps(cache))

    keep = []
    for d in cache.values():
        text = d["title"] + " " + d["desc"]
        if not re.match(r"\d", d["psc"]) or d["psc"][:2] not in OK_PSC:
            continue
        if BLOCKED_SA.search(d["sa"]) or PARTS_BUYER.search(d["org"]) or re.match(r"SP[EMR]", d["sol"]):
            continue
        if RED.search(text):
            continue
        d["tags"] = [name for name, rx in GOOD if rx.search(text + " " + d["org"])]
        keep.append(d)
    keep.sort(key=lambda d: d["due"])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(render(keep, now, len(live)), encoding="utf-8")
    print(f"wrote {OUT} with {len(keep)} bids", file=sys.stderr)


BOILER = re.compile(r"combined synopsis|only solicitation|written solicitation will not|FAR (sub)?part|"
                     r"RFO |incorporated|provisions and clauses|this announcement constitutes|"
                     r"in accordance with the format|sam\.gov|registered in|wide area workflow|WAWF", re.I)
WANT = re.compile(r"purchase|procure|requirement|seeking|request(s|ing)? (a )?quot|RFQ for|quote for|"
                  r"to provide|to supply|deliver|need", re.I)


def plain(d):
    """Rule-based plain-English summary pulled from the SAM.gov description."""
    text = d["desc"]
    sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+", text) if 25 < len(x.strip()) < 400]
    want = [x for x in sents if WANT.search(x) and not BOILER.search(x)][:2]
    qty = None
    for rx in (r"(?:quantity|qty)\s*(?:of|:)?\s*\(?(\d[\d,]*)\)?",
               r"\b(\d[\d,]*)\s*(?:\(\d+\)\s*)?(?:each|ea|units?|pcs|pieces|sets?|kits?|boxes|cases|pairs?)\b",
               r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|fifty)\s*\((\d+)\)"):
        m = re.search(rx, text, re.I)
        if m:
            qty = int(m.group(1).replace(",", "")) or None
            break
    parts = sorted(set(m.group(1) for m in re.finditer(
        r"(?:part\s*(?:number|no\.?|#)|P/N|model\s*(?:number|no\.?|#)?|mfr\.?\s*(?:part)?\s*#?)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-‐-–./]{3,24})",
        text, re.I)))[:4]
    money = sorted(set(re.findall(r"\$\s?\d[\d,]*(?:\.\d\d)?", text)))[:4]
    notes = []
    if re.search(r"FOB destination", text, re.I): notes.append("FOB destination: your price must include shipping to their door.")
    if re.search(r"or equal", text, re.I): notes.append("Brand name or equal: you can offer the named brand or a true equivalent.")
    if re.search(r"MIL-STD-129", text, re.I): notes.append("Needs MIL-STD-129 military shipping labels.")
    if re.search(r"lowest price technically acceptable|LPTA", text, re.I): notes.append("Lowest price that meets the specs wins.")
    if re.search(r"past performance", text, re.I): notes.append("They will look at past performance.")
    if re.search(r"attach", text, re.I): notes.append("Key details (quantities, specs) are in the attachments on SAM.gov.")
    return {"want": " ".join(want), "qty": qty, "parts": parts, "money": money, "notes": notes}


def render(rows, now, total):
    data = [{
        "sol": d["sol"], "title": d["title"], "org": d["org"], "state": d["state"],
        "due": d["due"][:16].replace("T", " "), "sa": d["sa"] or "Open to all",
        "tags": d["tags"], "new": d.get("first_seen") == now[:10],
        "url": f"https://sam.gov/opp/{d['id']}/view", "desc": d["desc"][:400], "id": d["id"],
        "city": d.get("city", ""), "contact": d.get("contact", ""), "cname": d.get("contact_name", ""),
        **plain(d),
    } for d in rows]
    return TEMPLATE.replace("__DATA__", json.dumps(data).replace("</", "<\\/")) \
                   .replace("__UPDATED__", now[:16].replace("T", " ") + " UTC") \
                   .replace("__TOTAL__", str(total))


TEMPLATE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>Westora Supply Co. - Open Gov Product Bids</title>
<style>
:root{--ink:#1d2430;--mute:#667085;--line:#e4e7ec;--bg:#f7f8fa;--acc:#1f5f8b;--warn:#b54708;--new:#067647;--bad:#b42318}
*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;color:var(--ink);background:var(--bg)}
header{background:#fff;border-bottom:1px solid var(--line);padding:20px 24px}
h1{margin:0;font-size:20px}header p{margin:4px 0 0;color:var(--mute);font-size:13px}
.bar{display:flex;flex-wrap:wrap;gap:8px;padding:14px 24px;position:sticky;top:0;z-index:2;background:var(--bg);border-bottom:1px solid var(--line)}
input,select,button{font:inherit;padding:7px 10px;border:1px solid var(--line);border-radius:6px;background:#fff}
input[type=search]{flex:1;min-width:200px}
main{padding:12px 24px 40px;max-width:1100px}
.card{background:#fff;border:1px solid var(--line);border-radius:8px;margin:8px 0}
.head{padding:12px 14px;cursor:pointer}.head:hover{background:#fafbfc}
.top{display:flex;justify-content:space-between;gap:12px;align-items:baseline}
.title{font-weight:600}.chev{color:var(--mute);margin-right:6px;display:inline-block;transition:transform .15s}
.open .chev{transform:rotate(90deg)}
.due{white-space:nowrap;font-variant-numeric:tabular-nums;font-size:13px}.soon{color:var(--warn);font-weight:600}
.meta{color:var(--mute);font-size:13px;margin-top:2px}
.tag{display:inline-block;font-size:11px;padding:1px 7px;border-radius:10px;background:#eef4f9;color:var(--acc);margin:6px 4px 0 0}
.tag.new{background:#ecfdf3;color:var(--new)}.tag.calc{background:#fef6ee;color:var(--warn)}.count{color:var(--mute);font-size:13px;margin:6px 0}
.body{display:none;border-top:1px solid var(--line);padding:14px;gap:20px;grid-template-columns:1.3fr 1fr}
.open .body{display:grid}@media(max-width:760px){.open .body{grid-template-columns:1fr}}
h3{font-size:13px;text-transform:uppercase;letter-spacing:.04em;color:var(--mute);margin:0 0 8px}
dl{margin:0;display:grid;grid-template-columns:110px 1fr;gap:4px 10px;font-size:14px}dt{color:var(--mute)}dd{margin:0}
ul{margin:8px 0 0;padding-left:18px;font-size:13px}.want{font-size:14px;margin:0 0 10px;background:#f8fafc;border-left:3px solid var(--acc);padding:8px 10px}
.calc label{display:grid;grid-template-columns:1fr 120px;align-items:center;font-size:14px;margin:6px 0}
.calc input{width:120px;text-align:right}.res{margin-top:10px;border-top:1px dashed var(--line);padding-top:8px;font-size:14px}
.res div{display:flex;justify-content:space-between;padding:2px 0}.res b{font-variant-numeric:tabular-nums}
.pos{color:var(--new)}.neg{color:var(--bad)}.small{font-size:12px;color:var(--mute);margin-top:8px}
a.full{display:inline-block;margin-top:12px;background:var(--acc);color:#fff;text-decoration:none;padding:8px 12px;border-radius:6px;font-size:14px}
</style></head><body>
<header><h1>Westora Supply Co. &middot; Open Government Product Bids</h1>
<p>Updated __UPDATED__ &middot; scanned __TOTAL__ open SAM.gov solicitations &middot; filtered to simple products a new small business can bid. Click any bid for a plain summary and profit calculator.</p></header>
<div class="bar"><input type="search" id="q" placeholder="Search title, agency, solicitation #">
<select id="sa"><option value="">Any eligibility</option><option value="ALL">Open to all</option><option value="SBA">Small business set-aside</option></select>
<select id="days"><option value="">Any deadline</option><option value="7">Due in 7+ days</option><option value="14">Due in 14+ days</option><option value="30">Due in 30+ days</option></select>
<select id="tag"><option value="">Any tag</option><option>Brand name or equal</option><option>FOB destination</option><option>GSA Instaquote</option><option value="NEW">New today</option><option value="CALC">I priced it</option></select></div>
<main><div class="count" id="count"></div><div id="list"></div></main>
<script>
const D=__DATA__;const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const money=n=>isFinite(n)?n.toLocaleString('en-US',{style:'currency',currency:'USD'}):'—';
const store=id=>JSON.parse(localStorage.getItem('gb:'+id)||'null');
const saName=s=>(!s||s==='NONE'||s==='Open to all')?'Anyone (not set aside)':s==='SBA'?'Small businesses only':s==='SBP'?'Small businesses (partial)':s;
const left=d=>Math.ceil((new Date(d.due.replace(' ','T')+'Z')-Date.now())/864e5);
const openSet=new Set();
function calcHTML(d){const v=store(d.id)||{qty:d.qty||1,cost:'',ship:'',fees:'',markup:15};
return `<div class="calc" data-id="${d.id}"><h3>Profit calculator</h3>
<label>Quantity<input type="number" min="0" data-k="qty" value="${esc(v.qty)}"></label>
<label>Your cost per unit ($)<input type="number" min="0" step="0.01" data-k="cost" value="${esc(v.cost)}" placeholder="supplier price"></label>
<label>Shipping total ($)<input type="number" min="0" step="0.01" data-k="ship" value="${esc(v.ship)}" placeholder="to their door"></label>
<label>Other costs ($)<input type="number" min="0" step="0.01" data-k="fees" value="${esc(v.fees)}" placeholder="fees, labels"></label>
<label>Markup %<input type="number" min="0" step="1" data-k="markup" value="${esc(v.markup)}"></label>
<div class="res"></div>
<div class="small">Your numbers save in this browser only. ${d.qty?'Quantity was read from the posting: double-check it in the full solicitation.':'Quantity not found in the summary: check the attachments.'}</div></div>`}
function calc(el){const g=k=>parseFloat(el.querySelector(`[data-k=${k}]`).value)||0;const v={};el.querySelectorAll('input').forEach(i=>v[i.dataset.k]=i.value);
localStorage.setItem('gb:'+el.dataset.id,JSON.stringify(v));
const q=g('qty'),c=g('cost'),sh=g('ship'),f=g('fees'),m=g('markup');const total=q*c+sh+f;const bid=total*(1+m/100);const unit=q?bid/q:0;const profit=bid-total;
el.querySelector('.res').innerHTML=c?`<div><span>Your total cost</span><b>${money(total)}</b></div><div><span>Bid price per unit</span><b>${money(unit)}</b></div>
<div><span>Total bid</span><b>${money(bid)}</b></div><div><span>Profit</span><b class="${profit>0?'pos':'neg'}">${money(profit)}</b></div>
<div><span>Margin on sale</span><b>${bid?(profit/bid*100).toFixed(1)+'%':'—'}</b></div><div><span>Cash you front</span><b>${money(total)}</b></div>`:'<div class="small">Enter your supplier cost to see bid price and profit.</div>';}
function summary(d){const L=left(d);return `<div><h3>In plain words</h3>
<p class="want">${esc(d.want||('They want to buy: '+d.title+'. Details are in the full solicitation.'))}</p>
<dl><dt>Item</dt><dd>${esc(d.title)}</dd><dt>How many</dt><dd>${d.qty?esc(d.qty.toLocaleString()):'Not stated here (see attachments)'}</dd>
${d.parts.length?`<dt>Part / model #</dt><dd>${d.parts.map(esc).join(', ')}</dd>`:''}
${d.money.length?`<dt>$ mentioned</dt><dd>${d.money.map(esc).join(', ')}</dd>`:''}
<dt>Buyer</dt><dd>${esc(d.org)}</dd><dt>Deliver to</dt><dd>${esc([d.city,d.state].filter(Boolean).join(', ')||'See solicitation')}</dd>
<dt>Quote due</dt><dd>${esc(d.due.slice(0,10))} (${L} day${L===1?'':'s'} left)</dd><dt>Who can bid</dt><dd>${esc(saName(d.sa))}</dd>
${d.contact?`<dt>Contact</dt><dd>${esc(d.cname)} &lt;${esc(d.contact)}&gt;</dd>`:''}<dt>Solicitation</dt><dd>${esc(d.sol)}</dd></dl>
${d.notes.length?'<ul>'+d.notes.map(n=>'<li>'+esc(n)+'</li>').join('')+'</ul>':''}
<a class="full" href="${d.url}" target="_blank" rel="noopener">Open full solicitation on SAM.gov &rarr;</a></div>`}
function draw(){const q=$('q').value.toLowerCase(),sa=$('sa').value,dmin=+$('days').value||0,tg=$('tag').value;
const r=D.filter(d=>{const open=!d.sa||d.sa==='NONE'||d.sa==='Open to all';
return (!q||(d.title+' '+d.org+' '+d.sol+' '+d.desc).toLowerCase().includes(q))&&(!sa||(sa==='ALL'?open:!open))
&&left(d)>=dmin&&(!tg||(tg==='NEW'?d.new:tg==='CALC'?!!(store(d.id)||{}).cost:d.tags.includes(tg)))});
$('count').textContent=r.length+' of '+D.length+' bids';
$('list').innerHTML=r.map(d=>{const L=left(d),priced=!!(store(d.id)||{}).cost,o=openSet.has(d.id);
return `<div class="card${o?' open':''}" id="c-${d.id}"><div class="head" data-id="${d.id}"><div class="top"><div class="title"><span class="chev">&#9656;</span>${esc(d.title)}</div>
<div class="due ${L<=7?'soon':''}">Due ${esc(d.due.slice(0,10))} &middot; ${L}d</div></div>
<div class="meta">${esc(d.sol)} &middot; ${esc(d.org)}${d.state?' &middot; '+esc(d.state):''} &middot; ${esc(saName(d.sa))}${d.qty?' &middot; Qty '+esc(d.qty.toLocaleString()):''}</div>
${d.new?'<span class="tag new">New today</span>':''}${priced?'<span class="tag calc">Priced</span>':''}${d.tags.map(t=>`<span class="tag">${esc(t)}</span>`).join('')}</div>
<div class="body">${o?summary(d)+calcHTML(d):''}</div></div>`}).join('');
document.querySelectorAll('.card.open .calc').forEach(calc);}
$('list').addEventListener('click',e=>{const h=e.target.closest('.head');if(!h)return;const id=h.dataset.id,card=$('c-'+id),d=D.find(x=>x.id===id);
if(openSet.has(id)){openSet.delete(id);card.classList.remove('open');}else{openSet.add(id);card.classList.add('open');
const b=card.querySelector('.body');b.innerHTML=summary(d)+calcHTML(d);calc(b.querySelector('.calc'));}});
$('list').addEventListener('input',e=>{const c=e.target.closest('.calc');if(c)calc(c);});
['q','sa','days','tag'].forEach(i=>$(i).addEventListener('input',draw));draw();
</script></body></html>"""

if __name__ == "__main__":
    main()
