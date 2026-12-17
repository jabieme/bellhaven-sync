"""SQLite stores with a shared transaction boundary."""
import sqlite3
import json
import getpass
from collections import Counter
from datetime import datetime,timezone
from directory import canonical,require

def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def connect(folder):
    db = sqlite3.connect(folder/'ledger.sqlite3',timeout=20,check_same_thread=False)
    db.row_factory = sqlite3.Row
    for schema in ('communities','review'):
        db.execute('ATTACH ? AS '+schema,(str(folder/(schema+'.sqlite3')),))
    for schema in ('main','communities','review'):
        require(db.execute('pragma '+schema+'.user_version').fetchone()[0] in (0,1),'Unknown database version')
    db.executescript("""
    CREATE TABLE IF NOT EXISTS proposal(key TEXT PRIMARY KEY,kind TEXT,slug TEXT,aid TEXT,
      data TEXT,first_run TEXT,last_seen_run TEXT,active INTEGER);
    CREATE TABLE IF NOT EXISTS generation(run TEXT PRIMARY KEY,source TEXT,metadata TEXT);
    CREATE TABLE IF NOT EXISTS review.audit(seq INTEGER PRIMARY KEY,at TEXT,reviewer TEXT,
      key TEXT,state TEXT,message TEXT,detail TEXT);
    CREATE TABLE IF NOT EXISTS review.pick(slug TEXT PRIMARY KEY,aid TEXT,at TEXT,reviewer TEXT);
    CREATE TABLE IF NOT EXISTS review.decision(key TEXT PRIMARY KEY,state TEXT,created TEXT,message TEXT);
    CREATE TABLE IF NOT EXISTS communities.scrape_run(run TEXT PRIMARY KEY,status TEXT,metadata TEXT);
    CREATE TABLE IF NOT EXISTS communities.community(slug TEXT PRIMARY KEY,data TEXT,last_seen_run TEXT,last_changed_run TEXT);
    CREATE TABLE IF NOT EXISTS communities.snapshot(run TEXT,slug TEXT,data TEXT,PRIMARY KEY(run,slug));
    CREATE VIEW IF NOT EXISTS communities.v_community_missing AS SELECT * FROM community WHERE
      last_seen_run<>(SELECT max(run) FROM scrape_run WHERE status='ok');
    """)
    for schema in ('main','communities','review'):
        if not db.execute('pragma '+schema+'.user_version').fetchone()[0]:
            db.execute('pragma '+schema+'.user_version=1')
    return db

def store_site(db,run,rows,meta):
    status = 'ok' if meta['complete'] and set(meta['issues']) <= {'MULTIPLE_CARE_TYPES'} else 'partial'
    with db:
        db.execute('insert into scrape_run values(?,?,?)',(run,status,canonical(meta)))
        for row in rows:
            s,data = row['slug'],canonical(row)
            db.execute('insert into snapshot values(?,?,?)',(run,s,data))
            if status=='ok':
                db.execute("""insert into community values(?,?,?,?) on conflict(slug) do update set
                data=excluded.data,last_seen_run=excluded.last_seen_run,
                last_changed_run=case when data<>excluded.data then excluded.last_changed_run else last_changed_run end""",
                           (s,data,run,run))
    return dict(changed=db.execute('select count(*) from community where last_changed_run=?',(run,)).fetchone()[0],
                missing=db.execute('select count(*) from v_community_missing').fetchone()[0])

def latest(db):
    record = db.execute("select * from scrape_run where status='ok' order by run desc limit 1").fetchone()
    require(record,'No complete saved directory')
    rows = [json.loads(r[0]) for r in db.execute('select data from snapshot where run=?',(record['run'],))]
    meta = json.loads(record['metadata'])
    require(len(rows)==meta['expected'],'Incomplete stored directory')
    return rows,meta,record['run']

def event(db,key,state,message='',created='',detail=None):
    db.execute('insert into audit(at,reviewer,key,state,message,detail) values(?,?,?,?,?,?)',
               (stamp(),getpass.getuser(),key,state,message,canonical(detail or {})))
    db.execute('insert or replace into decision values(?,?,?,?)',(key,state,created,message))

QUERY = """select p.*,coalesce(d.state,'pending') as state,coalesce(d.created,'') as created,
coalesce(d.message,'') as message from proposal p left join decision d using(key) """

def entry(db,key):
    row = db.execute(QUERY+'where p.key=?',(key,)).fetchone()
    require(row,'Unknown proposal')
    return dict(row)|json.loads(row['data'])

def pending(p):
    return p['state']=='partial' or (p['active'] and p['state']=='pending' and p['kind']!='CONFIRMED')

def queue(db,run,proposals,meta,source,preview=False):
    counts,new = Counter(),Counter()
    reverted = []
    db.execute('begin immediate')
    try:
        previous = {r['key']:r for r in db.execute(QUERY)}
        keys = {p['key'] for p in proposals}
        require(len(keys)==len(proposals),'Duplicate proposal key')
        for key,r in previous.items():
            if r['state'] in ('partial','sending'):
                counts[r['state']] += 1
            if key not in keys and r['active'] and r['state']=='pending' and (meta['complete'] or r['kind']!='NOT_ON_SITE'):
                db.execute('update proposal set active=0 where key=?',(key,))
                if r['kind']!='CONFIRMED':
                    counts['superseded'] += 1
        unfinished = {r['aid'] for r in previous.values() if r['state'] in ('sending','partial') and r['aid']}
        for p in proposals:
            k,kind = p['key'],p['kind']
            old = previous.get(k)
            if kind=='CONFIRMED':
                counts['confirmed'] += 1
            elif old and old['state']!='pending':
                counts['held'] += 1
                if old['state']=='applied':
                    reverted.append(p['slug'] or 'unlisted')
            elif p['aid'] in unfinished:
                continue
            elif old and old['active']:
                counts['still_pending'] += 1
            else:
                new[kind] += 1
            db.execute("""insert into proposal values(?,?,?,?,?,?,?,1) on conflict(key) do update set
              last_seen_run=excluded.last_seen_run,active=1,data=excluded.data""",
              (k,kind,p['slug'],p['aid'],canonical(p),run,run))
        db.execute('insert into generation values(?,?,?)',(run,source,canonical(meta)))
        states = Counter(r['state'] for r in db.execute(QUERY) if r['kind']!='CONFIRMED' and r['active'])
        counts['ambiguous'] = sum(r['kind']=='AMBIGUOUS' and pending(r) for r in db.execute(QUERY))
        if preview:
            db.rollback()
        else:
            db.commit()
        return dict(counts=counts,new_by_kind=new,new=sum(new.values()),states=states,
                    unusual=sum(new.values())>15,reverted_after_apply=reverted)
    except BaseException:
        db.rollback()
        raise

