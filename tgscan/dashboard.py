"""Trading-Desk dashboard: one self-contained HTML file built from desk.json.

Everything is embedded (no internet, no tracking), so the file can be opened
offline on the phone or sent to "Saved Messages". Only real logbook numbers are
shown: play money, no leverage.
"""
from __future__ import annotations

import html
import json
import time

import desk


def equity_points(book: "desk.Book") -> list[dict]:
    pts = [{"t": book.data["created"], "eq": book.data["money"], "label": "Start"}]
    eq = book.data["money"]
    done = sorted((x for x in book.trades if x["decision"] == "BUY" and x["status"] != "open"),
                  key=lambda x: x.get("exit_ts", x["ts"]))
    for x in done:
        eq += x.get("pnl", 0.0)
        pts.append({"t": x.get("exit_ts", x["ts"]), "eq": round(eq, 2),
                    "label": f"{x['symbol']} {x['ret']:+.0%}"})
    return pts


def max_drawdown(points: list[dict]) -> float:
    peak, worst = 0.0, 0.0
    for p in points:
        peak = max(peak, p["eq"])
        if peak:
            worst = min(worst, p["eq"] / peak - 1)
    return worst


def decision_rows(book: "desk.Book") -> list[dict]:
    rows = []
    for d in ("BUY", "WAIT", "SKIP"):
        all_ = [x for x in book.trades if x["decision"] == d]
        done = [x for x in all_ if x["status"] != "open"]
        rows.append({
            "d": d, "n": len(all_), "done": len(done),
            "target": sum(x["status"] == "target" for x in done),
            "stop": sum(x["status"] == "stop" for x in done),
            "timeout": sum(x["status"] == "timeout" for x in done),
            "avg": (sum(x["ret"] for x in done) / len(done)) if done else None,
        })
    return rows


def histogram(rets: list[float], lo: int = -40, hi: int = 100, step: int = 10) -> list[dict]:
    bins = [{"from": b, "to": b + step, "n": 0} for b in range(lo, hi, step)]
    for r in rets:
        p = max(lo, min(hi - step, r * 100))
        bins[int((p - lo) // step)]["n"] += 1
    return bins


def build(book: "desk.Book", sol: float | None = None, now: float | None = None) -> str:
    now = now or time.time()
    buys = [x for x in book.trades if x["decision"] == "BUY" and x["status"] != "open"]
    s = desk.stats(buys)
    pts = equity_points(book)
    start, eq = book.data["money"], book.equity()
    ret = eq / start - 1
    data = {
        "equity": pts,
        "start": start,
        "decisions": decision_rows(book),
        "hist": histogram([x["ret"] for x in buys]),
    }
    open_rows = [x for x in book.trades if x["status"] == "open"]
    log = sorted(book.trades, key=lambda x: x["ts"], reverse=True)[:60]

    def pct(v, digits=0):
        return "–" if v is None else f"{v * 100:+.{digits}f} %".replace(".", ",")

    def tile(label, value, sub="", tone=""):
        return (f'<div class="tile"><div class="tl">{label}</div><div class="tv {tone}">{value}</div>'
                f'<div class="ts">{sub}</div></div>')

    tone = lambda v: "" if v is None or abs(v) < 1e-9 else ("pos" if v > 0 else "neg")
    tiles = "".join([
        tile("Übungskonto", f"{desk.usd(eq, 2)} $", f"Start {desk.usd(start)} $ · {pct(ret, 1)}", tone(ret)),
        tile("SOL einfach halten", pct(sol, 1), "im gleichen Zeitraum", tone(sol)),
        tile("Trefferquote", f"{s['win_rate'] * 100:.0f} %" if s["n"] else "–",
             f"{s['n']} abgeschlossene BUY-Trades"),
        tile("Erwartung pro Trade", pct(s["expectancy"], 1) if s["n"] else "–",
             f"Ø Gewinn {pct(s['avg_win'])} · Ø Verlust {pct(s['avg_loss'])}" if s["n"] else "noch keine Daten",
             tone(s["expectancy"]) if s["n"] else ""),
        tile("Längste Verlustserie", str(s["worst_streak"]), "Trades in Folge"),
        tile("Größter Rückgang", pct(max_drawdown(pts), 1), "vom Höchststand", tone(min(0, max_drawdown(pts)))),
    ])

    beat = sol is not None and s["n"] > 0 and ret > sol
    hurdles = [
        ("50 Übungstrades", min(1.0, s["n"] / 50), f"{s['n']} / 50", s["n"] >= 50),
        ("Erwartung über 0", 1.0 if s["n"] and s["expectancy"] > 0 else 0.0,
         pct(s["expectancy"], 1) if s["n"] else "–", bool(s["n"] and s["expectancy"] > 0)),
        ("Besser als SOL halten", 1.0 if beat else 0.0, f"{pct(ret, 1)} vs. {pct(sol, 1)}", beat),
    ]
    hurdle_html = "".join(
        f'<div class="hr"><span class="hl">{"✓" if ok else "✗"} {name}</span>'
        f'<span class="hb"><i style="width:{v * 100:.0f}%" class="{"ok" if ok else ""}"></i></span>'
        f'<span class="hv">{txt}</span></div>' for name, v, txt, ok in hurdles)

    status = {"open": "offen", "target": "✓ Ziel", "stop": "✗ Stop", "timeout": "⏱ Zeit um"}

    def link(x):
        return (f'<a href="https://dexscreener.com/solana/{html.escape(x["mint"])}">'
                f'{html.escape(x["symbol"])}</a>')

    def row(x, show_open=False):
        if x["status"] == "open":
            last = x.get("last_px")
            r = (last / x["entry"] - 1) if last and x["entry"] else None
            res = f'<span class="{tone(r)}">{pct(r)}</span> <small>noch offen</small>' if r is not None else "–"
        else:
            res = f'<span class="{tone(x["ret"])}">{pct(x["ret"])}</span>'
            if x["decision"] == "BUY":
                res += f' <small>{x.get("pnl", 0):+.2f} $</small>'
        return (f'<tr><td>{time.strftime("%d.%m. %H:%M", time.localtime(x["ts"]))}</td><td>{link(x)}</td>'
                f'<td><b class="d {x["decision"]}">{x["decision"]}</b></td>'
                f'<td class="n wide">{desk.fmt_px(x["entry"])}</td><td>{status[x["status"]]}</td>'
                f'<td class="n">{res}</td></tr>')

    head = ("<tr><th>Zeit</th><th>Coin</th><th>Chef</th><th class='n wide'>Einstieg $</th>"
            "<th>Status</th><th class='n'>Ergebnis</th></tr>")
    open_html = ("<table>" + head + "".join(row(x) for x in open_rows) + "</table>") if open_rows \
        else '<p class="empty">Gerade nichts offen.</p>'
    log_html = ("<table>" + head + "".join(row(x) for x in log) + "</table>") if log \
        else '<p class="empty">Das Logbuch ist noch leer.</p>'
    dec_table = "".join(
        f"<tr><td>{r['d']}</td><td class='n'>{r['n']}</td><td class='n'>{r['done']}</td>"
        f"<td class='n'>{r['target']}</td><td class='n'>{r['stop']}</td><td class='n'>{r['timeout']}</td>"
        f"<td class='n'>{pct(r['avg'])}</td></tr>" for r in data["decisions"])
    eq_table = "".join(
        f"<tr><td>{time.strftime('%d.%m. %H:%M', time.localtime(p['t']))}</td><td>{html.escape(p['label'])}</td>"
        f"<td class='n'>{desk.usd(p['eq'], 2)} $</td></tr>" for p in pts)

    payload = json.dumps(data).replace("</", "<\\/")
    return (TEMPLATE
            .replace("%UPDATED%", time.strftime("%d.%m.%Y %H:%M", time.localtime(now)))
            .replace("%SINCE%", time.strftime("%d.%m.%Y", time.localtime(book.data["created"])))
            .replace("%TILES%", tiles).replace("%HURDLES%", hurdle_html)
            .replace("%OPEN%", open_html).replace("%LOG%", log_html)
            .replace("%DECTABLE%", dec_table).replace("%EQTABLE%", eq_table)
            .replace("%DATA%", payload))


TEMPLATE = r"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Trading Desk – Logbuch</title>
<style>
:root{color-scheme:dark;--bg:#111;--surface-1:#191919;--line:#2c2c2c;--grid:#262626;
 --text-primary:#efefef;--text-secondary:#9c9c9c;--series-1:#338ced;--pos:#338ced;--neg:#eb6263;
 --good:#0aac23;--critical:#dc3c3d;--mid:#383838}
@media (prefers-color-scheme:light){:root{color-scheme:light;--bg:#f4f4f4;--surface-1:#fff;--line:#e2e2e2;
 --grid:#eee;--text-primary:#191919;--text-secondary:#666;--series-1:#257de0;--pos:#257de0;--neg:#ec4647;
 --good:#0aac23;--critical:#dc3c3d;--mid:#efefef}}
*{box-sizing:border-box}body{margin:0;background:var(--bg)}
.viz-root{font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--text-primary);
 max-width:980px;margin:0 auto;padding:16px 12px 40px}
header{display:flex;justify-content:space-between;align-items:flex-end;flex-wrap:wrap;gap:8px;margin-bottom:14px}
h1{font-size:20px;margin:0}h2{font-size:15px;margin:0 0 10px}
.badge{display:inline-block;font-size:12px;padding:2px 8px;border-radius:99px;border:1px solid var(--line);
 color:var(--text-secondary);margin-right:6px}
.meta{color:var(--text-secondary);font-size:12px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin-bottom:12px}
.tile,.card{background:var(--surface-1);border:1px solid var(--line);border-radius:12px;padding:12px}
.tl{color:var(--text-secondary);font-size:12px}.tv{font-size:20px;white-space:nowrap;font-weight:650;margin:2px 0;
 font-variant-numeric:tabular-nums}.ts{color:var(--text-secondary);font-size:12px}
.pos{color:var(--text-primary)}.pos::before{content:"▲ ";color:var(--good);font-size:.7em}
.neg{color:var(--text-primary)}.neg::before{content:"▼ ";color:var(--critical);font-size:.7em}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:12px}
@media (max-width:720px){.grid2{grid-template-columns:1fr}}
.card{margin-bottom:12px}.sub{color:var(--text-secondary);font-size:12px;margin:-6px 0 8px}
svg{display:block;width:100%;height:auto;overflow:visible}
svg text{fill:var(--text-secondary);font-size:11px;font-variant-numeric:tabular-nums}
.hr{display:grid;grid-template-columns:170px 1fr 150px;gap:10px;align-items:center;margin:8px 0}
.hb{height:8px;background:var(--mid);border-radius:4px;overflow:hidden}
.hb i{display:block;height:100%;background:var(--series-1);border-radius:4px}.hb i.ok{background:var(--good)}
.hv{color:var(--text-secondary);font-size:12px;white-space:nowrap;font-variant-numeric:tabular-nums}
table{width:100%;border-collapse:collapse;font-size:13px}th{color:var(--text-secondary);font-weight:500;text-align:left}
th,td{padding:6px 4px;border-bottom:1px solid var(--line)}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
small{color:var(--text-secondary)}a{color:var(--text-primary)}
.d{font-size:11px;padding:1px 6px;border-radius:6px;border:1px solid var(--line);font-weight:600}
.scroll{overflow-x:auto}.empty{color:var(--text-secondary);margin:4px 0}
details{margin-top:8px}summary{color:var(--text-secondary);font-size:12px;cursor:pointer}
#tip{position:fixed;pointer-events:none;background:var(--surface-1);border:1px solid var(--line);border-radius:8px;
 padding:6px 8px;font-size:12px;display:none;z-index:9;box-shadow:0 4px 14px rgba(0,0,0,.25)}
footer{color:var(--text-secondary);font-size:12px;margin-top:16px}
@media (max-width:520px){.hr{grid-template-columns:1fr auto;row-gap:4px}.hl{grid-row:1;grid-column:1}.hv{grid-row:1;grid-column:2;text-align:right}.hb{grid-row:2;grid-column:1/3}.wide{display:none}}
</style></head>
<body><div class="viz-root">
<header><div><h1>🏦 Trading Desk – Logbuch</h1>
<span class="badge">nur Übungsgeld</span><span class="badge">kein Hebel</span><span class="badge">max. 0,5 % Risiko/Trade</span></div>
<div class="meta">seit %SINCE% · Stand %UPDATED%</div></header>
<div class="tiles">%TILES%</div>
<div class="card"><h2>Kontoverlauf</h2><p class="sub">nach jedem abgeschlossenen BUY-Übungstrade (gestrichelt: Startbetrag)</p>
<div id="eq"></div><details><summary>Als Tabelle</summary><div class="scroll"><table>
<tr><th>Zeit</th><th>Trade</th><th class="n">Konto</th></tr>%EQTABLE%</table></div></details></div>
<div class="grid2">
<div class="card"><h2>Hatte der Desk recht?</h2><p class="sub">Ø Ergebnis, wenn man jede Entscheidung gekauft hätte (nach Gebühren)</p>
<div id="dec"></div><details><summary>Als Tabelle</summary><div class="scroll"><table>
<tr><th>Chef</th><th class="n">alle</th><th class="n">fertig</th><th class="n">Ziel</th><th class="n">Stop</th><th class="n">Zeit</th><th class="n">Ø</th></tr>
%DECTABLE%</table></div></details></div>
<div class="card"><h2>Ergebnisse der BUY-Trades</h2><p class="sub">Anzahl Trades je Ergebnisbereich</p><div id="hist"></div></div>
</div>
<div class="card"><h2>Hürde vor echtem Geld</h2>%HURDLES%</div>
<div class="card"><h2>Offen</h2><div class="scroll">%OPEN%</div></div>
<div class="card"><h2>Logbuch (neueste zuerst)</h2><div class="scroll">%LOG%</div></div>
<footer>Kein Finanzrat. Alle Zahlen stammen aus deinem eigenen Übungs-Logbuch (desk.json) und zeigen auch die schlechten Tage.
Vergangene Übungstrades sagen nichts sicher über die Zukunft.</footer>
<div id="tip"></div>
<script>
const D=%DATA%;
const NS="http://www.w3.org/2000/svg",tip=document.getElementById("tip");
const el=(n,a,p)=>{const e=document.createElementNS(NS,n);for(const k in a)e.setAttribute(k,a[k]);if(p)p.appendChild(e);return e};
const css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const usd=v=>v.toLocaleString("de-CH",{minimumFractionDigits:2,maximumFractionDigits:2})+" $";
const pc=v=>(v>0?"+":"")+(v*100).toFixed(0)+" %";
function show(e,h){tip.innerHTML=h;tip.style.display="block";const x=Math.min(e.clientX+12,innerWidth-tip.offsetWidth-8);
 tip.style.left=x+"px";tip.style.top=(e.clientY-tip.offsetHeight-12)+"px"}
function hide(){tip.style.display="none"}
function empty(id,t){document.getElementById(id).innerHTML='<p class="empty">'+t+'</p>'}

function equity(){
 const P=D.equity;if(P.length<2)return empty("eq","Noch kein BUY-Übungstrade abgeschlossen. Die Kurve erscheint nach dem ersten.");
 const W=document.getElementById("eq").clientWidth||900,H=240,L=58,R=12,T=12,B=26,svg=el("svg",{viewBox:`0 0 ${W} ${H}`,role:"img","aria-label":"Kontoverlauf"});
 document.getElementById("eq").appendChild(svg);
 const t0=P[0].t,t1=P[P.length-1].t||t0+1,vals=P.map(p=>p.eq),lo0=Math.min(...vals,D.start),hi0=Math.max(...vals,D.start);
 const pad=(hi0-lo0)*.12||D.start*.01,lo=lo0-pad,hi=hi0+pad;
 const x=t=>L+(W-L-R)*(t-t0)/Math.max(1,t1-t0),y=v=>T+(H-T-B)*(1-(v-lo)/(hi-lo));
 for(let i=0;i<=4;i++){const v=lo+(hi-lo)*i/4;el("line",{x1:L,x2:W-R,y1:y(v),y2:y(v),stroke:css("--grid")},svg);
  el("text",{x:L-8,y:y(v)+4,"text-anchor":"end"},svg).textContent=Math.round(v).toLocaleString("de-CH")}
 el("line",{x1:L,x2:W-R,y1:y(D.start),y2:y(D.start),stroke:css("--text-secondary"),"stroke-dasharray":"4 4"},svg);
 [t0,t1].forEach((t,i)=>el("text",{x:x(t),y:H-6,"text-anchor":i?"end":"start"},svg).textContent=new Date(t*1000).toLocaleDateString("de-CH"));
 let d="";P.forEach((p,i)=>{d+=(i?`H${x(p.t)}V${y(p.eq)}`:`M${x(p.t)},${y(p.eq)}`)});
 el("path",{d,fill:"none",stroke:css("--series-1"),"stroke-width":2,"stroke-linejoin":"round"},svg);
 const last=P[P.length-1];el("circle",{cx:x(last.t),cy:y(last.eq),r:4,fill:css("--series-1"),stroke:css("--surface-1"),"stroke-width":2},svg);
 const cross=el("line",{y1:T,y2:H-B,stroke:css("--text-secondary"),visibility:"hidden"},svg);
 const dot=el("circle",{r:4,fill:css("--series-1"),stroke:css("--surface-1"),"stroke-width":2,visibility:"hidden"},svg);
 const hit=el("rect",{x:L,y:T,width:W-L-R,height:H-T-B,fill:"transparent"},svg);
 hit.addEventListener("pointermove",e=>{const r=svg.getBoundingClientRect(),tx=t0+(t1-t0)*((e.clientX-r.left)*W/r.width-L)/(W-L-R);
  let p=P[0];for(const q of P)if(q.t<=tx)p=q;cross.setAttribute("x1",x(p.t));cross.setAttribute("x2",x(p.t));
  dot.setAttribute("cx",x(p.t));dot.setAttribute("cy",y(p.eq));cross.style.visibility=dot.style.visibility="visible";
  show(e,`<b>${usd(p.eq)}</b><br>${p.label}<br><small>${new Date(p.t*1000).toLocaleString("de-CH")}</small>`)});
 hit.addEventListener("pointerleave",()=>{hide();cross.style.visibility=dot.style.visibility="hidden"});
}

function decisions(){
 const R=D.decisions.filter(r=>r.done);if(!R.length)return empty("dec","Noch keine Entscheidung abgeschlossen (nach spätestens 24 h).");
 const W=document.getElementById("dec").clientWidth||440,rowH=44,H=R.length*rowH+24,L=56,Rm=56,svg=el("svg",{viewBox:`0 0 ${W} ${H}`,role:"img","aria-label":"Ergebnis je Entscheidung"});
 document.getElementById("dec").appendChild(svg);
 const m=Math.max(.1,...R.map(r=>Math.abs(r.avg))),x0=L+(W-L-Rm)/2,sc=(W-L-Rm)/2/m;
 el("line",{x1:x0,x2:x0,y1:4,y2:H-20,stroke:css("--text-secondary")},svg);
 el("text",{x:x0,y:H-4,"text-anchor":"middle"},svg).textContent="0 %";
 R.forEach((r,i)=>{const yy=8+i*rowH,w=Math.max(2,Math.abs(r.avg)*sc),pos=r.avg>0;
  el("text",{x:0,y:yy+19,style:"fill:"+css("--text-primary")+";font-weight:600"},svg).textContent=r.d;
  el("text",{x:0,y:yy+33},svg).textContent=r.done+" fertig";
  const b=el("rect",{x:pos?x0+1:x0-1-w,y:yy+8,width:w,height:18,rx:4,fill:css(pos?"--pos":"--neg")},svg);
  el("text",{x:pos?x0+w+6:x0-w-6,y:yy+21,"text-anchor":pos?"start":"end",style:"fill:"+css("--text-primary")},svg).textContent=pc(r.avg);
  const h=el("rect",{x:L,y:yy,width:W-L,height:rowH-6,fill:"transparent"},svg);
  h.addEventListener("pointermove",e=>show(e,`<b>${r.d}</b>: ${r.done} abgeschlossen<br>Ziel ${r.target} · Stop ${r.stop} · Zeit um ${r.timeout}<br>Ø ${pc(r.avg)} ${r.d==="BUY"?"":(r.avg<=0?"→ der Desk lag richtig":"→ da wäre was drin gewesen")}`));
  h.addEventListener("pointerleave",hide)});
}

function hist(){
 const B=D.hist,N=Math.max(...B.map(b=>b.n));if(!N)return empty("hist","Noch keine abgeschlossenen BUY-Trades.");
 const W=document.getElementById("hist").clientWidth||440,H=200,L=24,T=10,Bm=28,bw=(W-L)/B.length,svg=el("svg",{viewBox:`0 0 ${W} ${H}`,role:"img","aria-label":"Verteilung der Ergebnisse"});
 document.getElementById("hist").appendChild(svg);
 const y=v=>T+(H-T-Bm)*(1-v/N);
 el("line",{x1:L,x2:W,y1:H-Bm,y2:H-Bm,stroke:css("--text-secondary")},svg);
 el("text",{x:L-6,y:y(N)+4,"text-anchor":"end"},svg).textContent=N;
 B.forEach((b,i)=>{const x=L+i*bw;if(i%(W<380?3:2)===0&&x<W-60)el("text",{x:x,y:H-12,"text-anchor":"middle"},svg).textContent=b.from+"%";
  if(!b.n)return;const h=H-Bm-y(b.n),neg=b.to<=0;
  el("path",{d:`M${x+1},${H-Bm}V${y(b.n)+4}q0,-4 4,-4H${x+bw-5}q4,0 4,4V${H-Bm}Z`,fill:css(neg?"--neg":"--pos")},svg);
  const hb=el("rect",{x:x,y:T,width:bw,height:H-T-Bm,fill:"transparent"},svg);
  hb.addEventListener("pointermove",e=>show(e,`${b.from} % bis ${b.to} %: <b>${b.n}</b> Trade${b.n>1?"s":""}`));
  hb.addEventListener("pointerleave",hide)});
 el("text",{x:W,y:H-12,"text-anchor":"end"},svg).textContent="≥ "+B[B.length-1].from+"%";
}
equity();decisions();hist();
matchMedia("(prefers-color-scheme: light)").addEventListener("change",()=>{["eq","dec","hist"].forEach(i=>document.getElementById(i).innerHTML="");equity();decisions();hist()});
let rt;addEventListener("resize",()=>{clearTimeout(rt);rt=setTimeout(()=>{["eq","dec","hist"].forEach(i=>document.getElementById(i).innerHTML="");equity();decisions();hist()},200)});
</script></div></body></html>
"""
