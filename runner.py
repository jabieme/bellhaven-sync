"""Run coordination, local retention and read-only queue generation."""
import json
import os
import secrets
import shutil
import sqlite3
import sys
import time
import tomllib
import zipfile
from contextlib import contextmanager,closing
from datetime import datetime,timezone,timedelta
from pathlib import Path
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError

from adapter import CRM,CRMError,manifest,verify
from directory import Fetch,scrape,canonical,require
from matching import match
from ledger import connect,store_site,latest,queue
from web import server

APP = Path(sys.argv[0]).resolve()
HOME = APP.parent if APP.is_file() else APP

def resource(name):
    if APP.suffix=='.pyz':
        with zipfile.ZipFile(APP) as z:
            return z.read(name)
    return (HOME/name).read_bytes()

def ny():
    now = datetime.now(timezone.utc)
    try:
        return now.astimezone(ZoneInfo('America/New_York')).isoformat(timespec='seconds')
    except ZoneInfoNotFoundError:
        # Windows may lack the IANA database. US Eastern rules since 2007.
        def sunday(m,d,h):
            x = datetime(now.year,m,d,h,tzinfo=timezone.utc)
            return x+timedelta(days=(6-x.weekday())%7)
        hours = -4 if sunday(3,8,7)<=now<sunday(11,1,6) else -5
        return now.astimezone(timezone(timedelta(hours=hours))).isoformat(timespec='seconds')

def trim(parent,keep):
    if parent.is_dir():
        for folder in sorted(parent.iterdir(),reverse=True)[keep:]:
            if folder.is_dir() and folder.name[:8].isdigit() and folder.resolve().parent==parent.resolve() and not folder.is_symlink():
                shutil.rmtree(folder)

def backup(db,data,run):
    folder = data/'backups'/run
    folder.mkdir(parents=True)
    for schema,name in [('main','ledger'),('review','review'),('communities','communities')]:
        with closing(sqlite3.connect(folder/(name+'.sqlite3'))) as dest:
            db.backup(dest,name=schema)
    trim(folder.parent,14)

def reparse(folder,config):
    files = verify(folder)
    def read(_,filename):
        require(folder/filename in files,'Missing cached page')
        return (folder/filename).read_text(encoding='utf8')
    return scrape(read,config['care'],config['site']['base_url'])

def crawl(folder,config):
    folder.mkdir(parents=True)
    fetch = Fetch(config['site'],folder)
    try:
        for attempt in range(2):
            try:
                return scrape(fetch.read,config['care'],fetch.base)
            except ValueError as exc:
                if str(exc)!='Repeated slug' or attempt:
                    raise
    finally:
        origin = folder/'origin.txt'
        origin.write_text(fetch.base,encoding='utf8')
        manifest(folder,[*folder.glob('*.html'),origin])

def output(rows):
    return ''.join(canonical(c)+'\n' for c in sorted(rows,key=lambda r:r['slug'])).encode()

def run_job(db,data,config,crm,scope,preview):
    run = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-')+secrets.token_hex(3)
    report = dict(mode=crm.label,run=run,start=ny(),scope=scope,preview=preview)
    stage = 'preflight'
    try:
        require(shutil.disk_usage(data).free>=10**9,'Low disk space')
        backup(db,data,run)
        report['backup'] = run
        stage = 'directory'
        source = run
        if scope=='match':
            rows,meta,source = latest(db)
        else:
            rows,meta = crawl(data/'raw'/run,config)
            require(meta['complete'] and meta.get('details')==meta['expected']
                    and set(meta['issues']) <= {'MULTIPLE_CARE_TYPES'},'Incomplete directory or unresolved issues')
            meta['capture'] = run
            source = meta.get('capture',run)
            report.update(store_site(db,run,rows,meta))
            folder = data/'exports'
            folder.mkdir(exist_ok=True)
            (folder/(run+'.jsonl')).write_bytes(output(rows))
        report['directory'] = meta
        require((set(meta['issues']) <= {'MULTIPLE_CARE_TYPES'} and meta['complete']),'Incomplete directory or unresolved issues')
        stage = 'snapshot'
        folder = data/'crm_snapshots'/run
        accounts,contacts = crm.snapshot(folder)
        trim(folder.parent,30)
        report.update(accounts=len(accounts),contacts=len(contacts))
        meta['dangling'] = sum(bool(a[k]) and a[k] not in accounts for a in accounts.values()
                               for k in ('parent_id','duplicate_of_account','chow_current_account'))
        stage = 'match'
        picks = dict(db.execute('select slug,aid from pick'))
        proposals = match(rows,accounts,contacts,crm.parent,meta['complete'],picks)
        for p in proposals:
            p['source_run'] = source
        stage = 'queue'
        report.update(queue(db,run,proposals,meta,source,preview))
        report['result'] = 'OK'
        return report
    except Exception as exc:
        report['result'] = 'Stopped at '+stage
        report['error'] = str(exc) if type(exc)==ValueError and stage in ('directory','preflight','match') else type(exc).__name__
        if isinstance(exc,CRMError):
            report['error'] = 'CRM status '+str(exc.code)
        if stage=='directory':
            with db:
                db.execute("insert or ignore into scrape_run values(?,'failed',?)",(run,'{}'))
        raise
    finally:
        report['end'] = ny()
        report['free_MB'] = shutil.disk_usage(data).free//1000000
        report['size_MB'] = sum(f.stat().st_size for f in data.rglob('*') if f.is_file())//1000000
        out = data/'reports'
        out.mkdir(exist_ok=True)
        text = '# '+crm.label+' · '+run+'\n\n'+'\n'.join('- '+k+' — '+canonical(v) for k,v in report.items())
        (out/(run+'.md')).write_text(text,encoding='utf8')
        with (data/'runs.jsonl').open('a',encoding='utf8') as log:
            print(canonical(report),file=log)
        if os.getenv('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf8') as summary:
                print(text,file=summary)
        print(canonical(report),flush=True)
        for f in (data/'raw').glob('*'):
            if f.name[:8].isdigit() and f.is_dir() and not f.is_symlink() and f.resolve().parent==(data/'raw').resolve() and time.time()-f.stat().st_mtime>90*86400:
                shutil.rmtree(f,ignore_errors=True)

@contextmanager
def exclusive(data,name):
    with closing(sqlite3.connect(data/(name+'.lock'),timeout=1800 if name=='job' else 0)) as lock:
        lock.execute('begin exclusive')
        yield

def refresh_directory(data,cfg,crm):
    require(crm.enabled,'Network access disabled')
    with exclusive(data,'job'),closing(connect(data)) as db:
        return run_job(db,data,cfg,crm,'full',False)

def main():
    import argparse
    cli = argparse.ArgumentParser(description='Bellhaven directory review')
    cli.add_argument('command',choices=['run','serve','init','reparse','check'])
    cli.add_argument('--scope',choices=['full','match'],default='full')
    cli.add_argument('--preview',action='store_true')
    cli.add_argument('--run-id')
    cli.add_argument('--port',type=int,default=8787)
    args = cli.parse_args()
    root = Path(os.getenv('BELLHAVEN_DATA_DIR',HOME/'var')).resolve()
    if os.getenv('GITHUB_WORKSPACE'):
        require('BELLHAVEN_DATA_DIR' in os.environ and not root.is_relative_to(Path(os.environ['GITHUB_WORKSPACE']).resolve()),
                'Set a private data folder outside the workspace')
    root.mkdir(parents=True,exist_ok=True)
    config_file = root/'config.toml'
    if args.command=='init':
        if not config_file.exists():
            config_file.write_bytes(resource('config.toml'))
        for name in ('README.md','daily.yml','schedule.ps1'):
            if not (HOME/name).exists():
                (HOME/name).write_bytes(resource(name))
        print(config_file)
        return
    cfg = tomllib.loads((config_file.read_bytes() if config_file.exists() else resource('config.toml')).decode())
    label = cfg['crm']['label']
    require(label=='LIVE','The reviewer requires the live CRM configuration')
    data = root/'LIVE'/'directory'
    data.mkdir(parents=True,exist_ok=True)
    if args.command=='reparse':
        import re
        require(args.run_id and re.fullmatch(r'\d{8}T\d{6}Z-[0-9a-f]{6}',args.run_id),'Specify a saved full run ID')
        rows,_ = reparse(root/label/'directory'/'raw'/args.run_id,cfg)
        sys.stdout.buffer.write(output(rows))
        return
    crm = CRM(cfg['crm'],root/'crm.dpapi')
    if args.command=='check':
        print('LIVE configuration loaded. Writes enabled:',crm.can_write,'· No requests sent.')
        return
    require(crm.enabled,'CRM requests are disabled')
    with closing(connect(data)) as db:
        if args.command=='run':
            with exclusive(data,'job'):
                run_job(db,data,cfg,crm,args.scope,args.preview)
        if args.command=='serve':
            refresh = lambda: refresh_directory(data,cfg,crm)
            with exclusive(data,'reviewer'),server(db,crm,args.port,refresh=refresh) as app:
                print(f'LIVE review at http://127.0.0.1:{app.server_port}/ - Ctrl+C to stop',flush=True)
                app.serve_forever()
