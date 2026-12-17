"""Loopback, server-rendered review desk. No third-party assets."""
import csv
import io
import json
import secrets
import time
import getpass
from collections import Counter
from html import escape
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import threading
from urllib.parse import urlsplit,parse_qsl,urlencode

from adapter import CRMError,FIELDS,collect
from approval import fresh,send,reconcile
from directory import require
from ledger import QUERY,entry,event,pending,stamp
from matching import billed,history

ORDER = 'CHOW CHOW_LINK REPARENT MARK_DUPLICATE CHECK_LOCATION CHECK_CARE CREATE UPDATE_FIELDS AMBIGUOUS SAME_ADDRESS_OTHER_PARENT NOT_ON_SITE'.split()
STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f4f6f8;color:#1c3044;font:15px/1.55 system-ui}
main,nav{max-width:1110px;margin:auto;padding:0 24px}nav,.row{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
nav{height:74px}header,section,.tile{background:white;border:1px solid #dfe5eb}
nav b{font-size:19px;margin-right:auto}main{padding-bottom:80px}section,.tile{border-radius:12px;padding:20px;margin:15px 0}
h1{font-size:32px;letter-spacing:-1px;margin:32px 0 4px}h2{font-size:19px;margin:0 0 12px}
a{color:#185aa5;text-decoration:none}a:hover{text-decoration:underline}
small,.sub{color:#53677c}small{display:block}table{width:100%;border-collapse:collapse;text-align:left}
th{color:#546980;font-size:13px}td,th{padding:12px 8px;border-bottom:1px solid #e6ebef;overflow-wrap:anywhere}
td{vertical-align:top}tr:last-child td{border:0}tr:hover{background:#f7faff}
mark,.chip{display:inline-block;background:#ddf5ed;color:#166654;border-radius:6px;padding:4px 9px;font-weight:600;font-size:13px}
.blue{background:#e1efff;color:#14559f}.red{background:#ffe3e0;color:#982d28}.amber,mark{background:#fff1d5;color:#844600}
.tile{flex:1;padding:14px 20px;margin-bottom:0}.tile b{font-size:26px;display:block}
button,.button,select,input{font:inherit;padding:9px 14px;border:1px solid #c6d4df;border-radius:7px;color:#234563;background:white}
button,.button{cursor:pointer;font-weight:600}button:hover,.button:hover{border-color:#186bb2}
.primary{background:#155895;color:white;border-color:#155895}form{display:inline-flex;gap:8px;flex-wrap:wrap}
code{font-size:12px}section{overflow:auto}summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere}
@media(max-width:670px){nav{height:auto;padding:14px}main{padding:0 12px}section{padding:10px}table{font-size:13px}}
"""
def e(v):
    return escape(str(v)) if v is not None and v!='' else '—'

def title(s):
    return s.replace('_',' ').title()

def table(cols,rows):
    return '<table><tr>'+''.join('<th>'+e(k)+'</th>' for k in cols)+'</tr>'+''.join(
        '<tr>'+''.join('<td>'+v+'</td>' for v in r)+'</tr>' for r in rows)+'</table>'

def badge(a):
    if not a:
        return '<span class=chip>New account · No billing check</span>'
    color,label = ('red','CHOW · Preserve old account') if billed(a) else ('amber','Re-parent allowed') if history(a) else ('','No billing history')
    return f'<span class="chip {color}">{label} · Revenue {a["lifetime_revenue"]:,} / AR {a["outstanding_ar"]:,}</span>'

def diff(before,changes,site=None):
    fields = list(changes) if site is None else ['name','parent_id',*FIELDS[1:],'street2','note','chow_current_account','duplicate_of_account']
    rows = []
    for k in fields:
        proposed = '<mark>+ '+e(changes[k])+'</mark>' if k in changes else '—'
        current = e(before.get(k))
        if k=='parent_id' and before.get('parent_name'):
            current += '<small>'+e(before['parent_name'])+'</small>'
        web = [e(site.get(k))] if site is not None else []
        rows.append([title(k),*web,current,proposed])
    return table(['Field',*(['Website'] if site is not None else []),'CRM','Proposed'],rows)

def button(action,key,label,extra='',style=''):
    return f'<form method=post action="/{action}"><input type=hidden name=k value="{e(key)}">{extra}<button class="{style}">{e(label)}</button></form>'

def desk(db,query,controls=''):
    rows = list(db.execute(QUERY))
    items = [r for r in rows if pending(r)]
    stats = Counter(r['state'] for r in rows)
    h = '<h1>Review queue</h1><div class=sub>Bellhaven Senior Living &nbsp; / &nbsp; Account changes</div>'
    h += controls
    gen = db.execute('select * from generation order by run desc limit 1').fetchone()
    if gen:
        m = json.loads(gen['metadata'])
        if not m['complete']:
            h += f'<p class="chip amber">{m["found"]} of {m["expected"]} listings · {m.get("details",0)} with address details · Missing accounts excluded</p>'
        elif m.get('capture'):
            h += f'<p class="chip">Website capture · {m["pages"]} pages · {m["details"]} addresses · {e(m["capture"])}</p>'
        h += f'<small>Last run &nbsp; {e(gen["run"])}</small>'
        if m.get('dangling'):
            h += '<p class="chip red">Unresolved CRM links · '+e(m['dangling'])+'</p>'
    h += '<div class=row>'+''.join(f'<div class=tile>{s}<b>{v}</b></div>' for s,v in
        [('Pending',len(items)),('Applied',stats['applied']),('Rejected',stats['rejected']),('Blocked / failed',stats['blocked']+stats['failed'])])+'</div>'
    for r in rows:
        if r['state'] in ('sending','partial'):
            h += f'<p><a class="chip red" href="/item?k={r["key"]}">Check unfinished {title(r["kind"])} · {e(r["slug"])}</a></p>'
    h += '<section><form method=get>'
    for name,opts in [('kind',ORDER),('confidence',['high','medium','low'])]:
        h += f'<select aria-label="{name}" name="{name}"><option value="">All {name} levels</option>'
        h += ''.join(f'<option value="{o}" {"selected" if query.get(name)==o else ""}>{title(o)}</option>' for o in opts)+'</select>'
    h += '<button>Filter</button></form><p></p>'
    lines = []
    for r in sorted(items,key=lambda r:(ORDER.index(r['kind']),r['slug'])):
        p = json.loads(r['data'])
        if any(query.get(k) and p[k]!=query[k] for k in ('kind','confidence')):
            continue
        link = '/item?k='+p['key']
        name = p['site'].get('name') or p['aid']
        lines.append([f'<a href="{link}"><b>{e(name)}</b></a><small>{e(p["aid"])}</small>',
                      title(p['kind']),', '.join(map(title,p['changes'])) or 'Review details',
                      e(p['confidence']),f'<a href="{link}">Review →</a>'])
    return h+(table(['Community','Action','Fields','Confidence',''],lines) if lines else '<h2>No pending changes in this view</h2>')+'</section>'

def proposal(db,crm,p):
    k,site,ev = p['key'],p['site'],p['evidence']
    a = crm.account(p['aid']) if p['aid'] else {}
    h = f'<h1>{e(site.get("name") or a.get("name"))}</h1><p>{title(p["kind"])} · {e(p["confidence"])} confidence · {e(p["state"])} · {e(p["message"])}</p>'+badge(a)
    if p['kind']=='REPARENT':
        h += '<p class="chip amber">Parent correction · '+e(a.get('parent_name') or 'No parent')+' → Bellhaven Senior Living</p>'
    h += f'<section><h2>Account comparison</h2><code>{e(p["aid"])}</code>'
    if p['kind'] in ('CHECK_LOCATION','CHECK_CARE'):
        h += '<p class="chip amber">'+e(ev['rule'])+'</p>'
    if site and not site.get('billing_street'):
        h += '<p class="sub">Listing only. No website street or ZIP was provided. Verify the location before creating a record.</p>'
    if p['kind']=='CHOW':
        h += '<p>Proposed new parent for the new record · Bellhaven Senior Living.</p><p>Keep the old parent and every old field except the current-account link.</p>'
    if p['created']:
        h += '<p>Created account '+e(p['created'])+'</p>'
    if p['kind']=='MARK_DUPLICATE' and ev['contacts']:
        h += f'<p class="chip amber">{ev["contacts"]} linked contacts will remain on the old record.</p>'
    h += diff(a,{f:v[1] for f,v in p['changes'].items()},site)+'</section>'
    if p['create']:
        h += '<section><h2>New Bellhaven account</h2>'+diff({},p['create'])+'</section>'
    scores = ev['candidates']
    gap = round(scores[0]['score']-scores[1]['score'],3) if len(scores)>1 else None
    def yes(v):
        return 'unknown' if v is None else 'yes' if v else 'no'
    h += f'<section><h2>Match evidence · {e(ev["rule"])}</h2>'
    h += f'<p>Same city and state · Address first, then name ≥ 0.90 with gap ≥ 0.15. Gap {e(gap)}.</p>'
    h += table(['Candidate','Street + ZIP','Ratio','Jaccard','Best'],[
        [e(s['name'])+'<small>'+e(s['id'])+' · '+e(s['parent'])+'<br>'+e(s['street'])+'<br>'+e(s['name_key'])+' / '+e(s['street_key'])+'</small>',
        yes(s['address']),*[f'{s[x]:.3f}' for x in ('ratio','jaccard','score')]] for s in scores])
    if len(ev['cluster'])>1:
        h += '<p>Primary '+e(ev['primary'])+' · Ranked by Bellhaven parent, billing history, exact street, completeness, then lowest ID.</p>'+e(', '.join(ev['cluster']))
    h += f"""<p>Administrator agrees · {yes(ev['admin'])} &nbsp; Phone agrees · {yes(ev['phone'])} (support only)</p>
    <p>{e(', '.join(site.get('care',[])))} → {e(site.get('care_type'))} &nbsp; {e(site.get('notice',''))}</p>
    <small>Match keys · {e(site.get('name_key'))} / {e(site.get('street_key'))}<br>
    Source · {e(site.get('source'))} · Scrape {e(p.get('source_run'))} · Queue {e(p['last_seen_run'])}</small></section>"""
    h += f'<section class=row><a href="/item?k={k}">Refresh from CRM</a>'
    if not crm.can_write:
        h += '<span class="chip red">Read only · No changes can be sent</span>'
    elif pending(p):
        if p['kind'] in ('CHECK_LOCATION','CHECK_CARE'):
            h += '<p>Evidence only · No CRM change proposed.</p>'+button('ack',k,'Mark reviewed')
        elif p['kind']!='AMBIGUOUS':
            h += button('confirm',k,'Finish step 2' if p['created'] else 'Approve…',style='primary')
        h += button('reject',k,'Reject','<input name=reason maxlength=180 placeholder="Optional reason">')
    elif p['state']=='sending':
        h += button('check',k,'Recheck result')
    elif p['active'] and p['state'] in ('rejected','failed','blocked','applied','reviewed'):
        h += button('reopen',k,'Reopen for review')
    return h+'</section>'+history_page(db,p)

def history_page(db,p=None):
    sql = 'select a.*,p.slug,p.kind,p.aid from audit a join proposal p using(key)'
    args = ()
    if p:
        sql += " where (p.slug=? and p.slug<>'') or (p.aid=? and p.aid<>'')"
        args = (p['slug'],p['aid'])
    rows = db.execute(sql+' order by seq desc',args)
    return '<section><h2>Decision history</h2><a href="/audit.csv">Export private CSV</a>'+table(
        ['When · UTC','Change','State','Result'],[[e(r['at'])+'<small>'+e(r['reviewer'])+'</small>',
        f'<a href="/item?k={r["key"]}">{e(r["slug"] or r["aid"])}</a><small>{title(r["kind"])}</small>',
        e(r['state']),e(r['message'])+'<details><summary>Audit</summary><pre>'+e(json.dumps(json.loads(r['detail']),indent=2))+'</pre></details>'] for r in rows])+'</section>'

def export(db):
    buf = io.StringIO()
    out = csv.writer(buf)
    rows = db.execute('select * from audit order by seq')
    out.writerow([x[0] for x in rows.description])
    for r in rows:
        out.writerow([("'" if str(x).lstrip().startswith(('=','+','-','@')) else '')+str(x) for x in r])
    return buf.getvalue()


def server(db,crm,port=8787,host='127.0.0.1',refresh=None):
    require(host=='127.0.0.1','Loopback only')
    confirmations = {}
    for row in db.execute("select key from decision where state='sending'").fetchall():
        reconcile(db,crm,row[0])

    gate = threading.Lock()
    scan = dict(running=False,message='',nonce=secrets.token_urlsafe(24))

    def rescrape():
        try:
            report = refresh()
            message = f"Updated {report['directory']['found']} communities · {report['new']} new review items."
        except Exception:
            message = 'Re-scrape failed. Check the last successful capture and the local run report before retrying.'
        with gate:
            scan.update(running=False,message=message)

    def controls():
        if not refresh:
            return ''
        if scan['running']:
            return '<p class="chip blue">Re-scraping the website… Review actions will resume when matching finishes.</p>'
        return ('<div class=row style="margin-top:16px">'+button('rescrape',scan['nonce'],'Re-scrape website',style='primary')
                +'<small>Refresh listings and matches · No CRM writes</small></div>'
                + ('<p role=status>'+e(scan['message'])+'</p>' if scan['message'] else ''))
    class App(BaseHTTPRequestHandler):
        timeout = 15
        def log_message(self,*args):
            pass

        def reply(self,html,status=200,csv_file=False):
            if not csv_file:
                label = 'red'
                html = f"""<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
                <title>Bellhaven · Account review</title><style>{STYLE}</style><header><nav>
                <b>Bellhaven &nbsp; <span class="chip {label}">{crm.label}{(' · WRITES ENABLED' if crm.can_write else ' · READ ONLY') if crm.label=='LIVE' else ''}</span></b>
                <a href="/">Queue</a><a href="/history">History</a></nav></header><main>{html}</main></html>"""
            data = html.encode()
            self.send_response(status)
            if scan['running'] and self.command=='GET' and urlsplit(self.path).path=='/':
                self.send_header('Refresh','5')
            self.send_header('Content-Type',('text/csv' if csv_file else 'text/html')+'; charset=utf-8')
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header('X-Content-Type-Options','nosniff')
            self.end_headers()
            self.wfile.write(data)

        def handle_request(self):
            origin = 'http://127.0.0.1:'+str(self.server.server_port)
            if self.headers.get('Host')!=origin[7:]:
                return self.reply('Invalid host',403)
            url = urlsplit(self.path)
            path = url.path
            if self.command=='GET':
                q = dict(parse_qsl(url.query,max_num_fields=8))
                if path=='/':
                    return self.reply(desk(db,q,controls()))
                if path=='/history':
                    return self.reply(history_page(db))
                if path=='/audit.csv':
                    return self.reply(export(db),csv_file=True)
                if path=='/item':
                    return self.reply(proposal(db,crm,entry(db,q.get('k',''))))
                return self.reply('Not found',404)
            if self.headers.get('Origin')!=origin or self.headers.get_content_type()!='application/x-www-form-urlencoded':
                return self.reply('Invalid origin or form',403)
            size = int(self.headers.get('Content-Length',0))
            require(0<size<=4096,'Invalid form')
            form = dict(parse_qsl(self.rfile.read(size).decode(),max_num_fields=5))
            key = form.get('k','')
            require(not scan['running'],'Website refresh in progress. Please wait for matching to finish.')
            if path=='/rescrape':
                require(refresh and key==scan['nonce'],'Reload the queue before refreshing.')
                scan.update(running=True,nonce=secrets.token_urlsafe(24))
                confirmations.clear()
                threading.Thread(target=rescrape,daemon=True).start()
                self.send_response(303)
                self.send_header('Location','/')
                self.end_headers()
                return
            if not crm.can_write:
                return self.reply('Live CRM is read-only',403)
            p = entry(db,key)
            link = f'<a href="/item?k={key}">Review current values</a>'
            if path=='/confirm':
                plan = fresh(crm,p)
                now = time.monotonic()
                for t in list(confirmations):
                    if confirmations[t][0]<now:
                        confirmations.pop(t)
                token = secrets.token_urlsafe(24)
                confirmations[token] = (now+600,key,plan)
                h = f'<h1>Confirm change · {crm.label}</h1><p>{title(p["kind"])} · {e(p["site"].get("name") or plan["before"].get("name"))} · {e(p["aid"])}</p>'+badge(plan['before'])
                if plan['create']:
                    h += '<section><h2>Create an account under Bellhaven</h2>'+diff({},plan['create'])+'</section>'
                if plan['patch']:
                    label = 'Link only the old account to the new ID. Keep the old parent.' if p['kind']=='CHOW' else 'Update these account fields'
                    h += '<section><h2>'+label+'</h2>'+diff(plan['before'],plan['patch'])+'</section>'
                hidden = f'<input type=hidden name=t value="{token}">'
                return self.reply(h+'<div class=row>'+button('cancel',key,'Cancel',hidden)+
                                  button('send',key,'Yes, send to CRM',hidden,'primary')+'</div>')
            if path in ('/send','/cancel'):
                ticket = confirmations.pop(form.get('t',''),None)
                require(ticket and ticket[1]==key and ticket[0]>time.monotonic(),'Confirmation missing or expired')
                if path=='/cancel':
                    return self.reply('<h1>Cancelled</h1><p>Nothing sent.</p>'+link)
                result = send(db,crm,key,ticket[2])
                h = f'<h1>{title(result["state"])}</h1><p>{e(result["message"])} {e(result["created"])}</p>'
                for r in db.execute("select detail,message from audit where key=? and seq>(select max(seq) from audit where key=? and message='Confirmed') order by seq",(key,key)):
                    d = json.loads(r['detail'])
                    if 'fields' in d:
                        h += '<section><h2>'+e(r['message'])+'</h2>'+table(['Field','Before','After'],
                             [[title(k),e(d['before'].get(k)),e(d['after'].get(k))] for k in d['fields']])+'</section>'
                return self.reply(h+link+' &nbsp; <a href="/">Next proposal →</a>')
            if path=='/check':
                reconcile(db,crm,key)
            else:
                with db:
                    db.execute('begin immediate')
                    p = entry(db,key)
                    if path=='/reopen':
                        require(p['active'] and p['state'] in ('failed','blocked','applied','rejected','reviewed'),'Cannot reopen')
                        event(db,key,'pending','Reopened',p['created'] if p['state']=='rejected' else '')
                    elif path=='/ack':
                        require(pending(p) and p['kind'] in ('CHECK_LOCATION','CHECK_CARE'),'Invalid review')
                        event(db,key,'reviewed','Evidence reviewed · no CRM change')
                    elif path=='/reject':
                        require(pending(p),'Already decided')
                        event(db,key,'rejected',form.get('reason','')[:180],p['created'])
                    elif path=='/pick':
                        aid = form.get('aid')
                        require(pending(p) and p['kind'] in ('AMBIGUOUS','CREATE') and aid in [s['id'] for s in p['evidence']['candidates']],'Invalid choice')
                        db.execute('insert or replace into pick values(?,?,?,?)',(p['slug'],aid,stamp(),getpass.getuser()))
                        event(db,key,'picked','Selected for next run',detail=dict(aid=aid))
                    else:
                        raise ValueError('Unknown action')
            self.send_response(303)
            self.send_header('Location','/item?k='+key)
            self.end_headers()

        def do_GET(self):
            with gate:
                self.dispatch()

        def dispatch(self):
            try:
                self.handle_request()
            except (ValueError,CRMError) as exc:
                db.rollback()
                self.reply('<h1>Review required</h1><p>'+e(exc)+'</p><a href="/">Return to queue</a>',409)
            except Exception:
                db.rollback()
                self.reply('<h1>Check History before retrying</h1>',500)
        do_POST = do_GET

    return ThreadingHTTPServer((host,port),App)
