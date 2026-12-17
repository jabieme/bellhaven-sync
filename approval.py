"""Read-only preflight and the one confirmed CRM write path."""
import json
from urllib.request import Request
from adapter import CRMError,FIELDS,collect,valid_id,validate
from directory import canonical,require,street_key,name_key
from ledger import event,entry,pending
from matching import billed,history

EDIT = set(FIELDS)
FLAGS = {'status','note'}
ALLOWED = dict(UPDATE_FIELDS=EDIT, REPARENT=EDIT|{'parent_id'}, CREATE=set(),
               CHOW={'chow_current_account'}, CHOW_LINK={'chow_current_account'},
               MARK_DUPLICATE=FLAGS|{'duplicate_of_account'}, SAME_ADDRESS_OTHER_PARENT=FLAGS,NOT_ON_SITE=FLAGS)

def matches(crm,body):
    rows = collect(crm.pages('accounts'),'accounts')
    return [a for a in rows.values() if a['parent_id']==crm.parent and not a['duplicate_of_account']
            and name_key(a['name'])==name_key(body['name'])
            and (street_key(a['billing_street'])==street_key(body['billing_street']) if body.get('billing_street')
                 else all(a[k].casefold()==body[k].casefold() for k in ('billing_city','billing_state')))]

def fresh(crm,p):
    require(pending(p),'Already decided or superseded')
    kind,body,created = p['kind'],p['create'],p['created']
    require(kind in ALLOWED and set(p['changes'])<=ALLOWED[kind],'Fields not allowed')
    require(bool(body)==(kind in ('CHOW','CREATE')),'Invalid create plan')
    if body:
        require(set(body)<=EDIT|{'parent_id','note'} and body.get('parent_id')==crm.parent
                and body.get('name') and body.get('status')=='Active' and all(body.values()),'Invalid new account')
        if not created:
            require(not matches(crm,body),'Possible existing Bellhaven account. Run matching again.')
    a = crm.account(p['aid']) if p['aid'] else {}
    patch = {k:v for k,(_,v) in p['changes'].items()}
    target = {}
    require((kind=='CREATE')==(not a) and (a or body),'Invalid account plan')
    if a:
        require(a['account_id']!=crm.parent and not a['duplicate_of_account'] and not a['chow_current_account'],
                'Preserved or duplicate account')
        require(patch and all(a[k]==old and isinstance(new,str) and new.strip() for k,(old,new) in p['changes'].items()),
                'Account changed. Run matching again.')
        require('note' not in patch or patch['note'].startswith(a['note']),'Existing note must be retained')
        require('parent_id' not in patch or patch['parent_id']==crm.parent and not billed(a),'Billing rule prevents re-parenting')
        if kind=='REPARENT':
            require('parent_id' in patch and a['parent_id']!=crm.parent,'Wrong parent')
        if kind in ('UPDATE_FIELDS','NOT_ON_SITE'):
            require(a['parent_id']==crm.parent,'Parent changed')
        if kind in ('REPARENT','UPDATE_FIELDS'):
            require(patch.get('status','Active')=='Active','Invalid status')
        if kind in ('SAME_ADDRESS_OTHER_PARENT','NOT_ON_SITE'):
            require(patch.get('status',a['status'])=='Needs Review','Invalid review status')
        if kind=='MARK_DUPLICATE':
            require(not history(a) and patch.get('status',a['status'])=='Inactive' and 'duplicate_of_account' in patch,
                    'Cannot mark this account as a duplicate')
        if kind in ('CHOW','CHOW_LINK'):
            require(billed(a) and a['parent_id']!=crm.parent and set(patch)=={'chow_current_account'},'CHOW precondition failed')
            if kind=='CHOW':
                require(patch['chow_current_account']=='NEW','Invalid CHOW plan')
                if created:
                    patch['chow_current_account'] = created
        link = patch.get('duplicate_of_account') or patch.get('chow_current_account')
        if link and link!='NEW':
            target = crm.account(link)
            require(link!=a['account_id'] and target['parent_id']==crm.parent and not target['duplicate_of_account']
                    and not target['chow_current_account'],'Invalid survivor or CHOW target')
            if created:
                require(all(target[k]==v for k,v in body.items()),'Created account changed')
    return dict(before=a,target=target,patch=patch,create=None if created else body,run=p['last_seen_run'])

def contains(row,fields):
    return all(row.get(k)==v for k,v in fields.items())

def reconcile(db,crm,key):
    """Only GETs. Never repeat a create when the outcome is uncertain."""
    p = entry(db,key)
    if p['state']!='sending':
        return
    created = p['created']
    try:
        if p['create'] and not created:
            found = matches(crm,p['create'])
            require(len(found)<=1,'Multiple possible creations. Check CRM.')
            if found:
                require(contains(found[0],p['create']),'Check possible creation')
                created = found[0]['account_id']
        after = crm.account(p['aid'] or created) if p['aid'] or created else {}
        patch = {k:created if v=='NEW' and k=='chow_current_account' else v for k,(_,v) in p['changes'].items()}
        if (not p['create'] or created) and contains(after,patch):
            state = 'applied'
        elif created:
            state = 'partial'
        else:
            state = 'pending'
        with db:
            event(db,key,state,'Rechecked after interruption',created,dict(after=after))
    except (CRMError,ValueError):
        return

def send(db,crm,key,confirmation):
    """Called only by a consumed, same-origin confirmation form."""
    db.execute('begin immediate')
    try:
        p = entry(db,key)
        require(pending(p),'Already decided or superseded')
        try:
            plan = fresh(crm,p)
            require(plan==confirmation,'Account changed since confirmation. Review current values.')
        except (CRMError,ValueError) as exc:
            if isinstance(exc,CRMError) and exc.code!=404:
                raise
            event(db,key,'partial' if p['created'] else 'blocked',str(exc),p['created'],confirmation)
            db.commit()
            raise
        created = p['created']
        event(db,key,'sending','Confirmed',created,plan)
        db.commit()
    except BaseException:
        db.rollback()
        raise

    def write(method,aid,fields):
        path = '/accounts'+('/'+aid if aid else '')
        req = Request(crm.base+path,data=canonical(fields).encode(),method=method,
                      headers={'Content-Type':'application/json'})
        code,response = crm._read(req)
        row = validate(response,'accounts')
        require(code==(201 if method=='POST' else 200) and (not aid or row['account_id']==aid)
                and contains(row,fields),'Check CRM response')
        with db:
            event(db,key,'sending',f'{method} {path} · {code}',created if aid else row['account_id'],
                  dict(method=method,path=path,code=code,fields=fields,before=plan['before'] if aid else {},after=row))
        return row['account_id']

    try:
        if plan['create']:
            created = write('POST','',plan['create'])
            if p['aid']:
                require(crm.account(p['aid'])==plan['before'],'Old account changed after creation')
                plan = fresh(crm,p|dict(state='partial',created=created))
        if plan['patch']:
            write('PATCH',p['aid'],plan['patch'])
        after = crm.account(p['aid'] or created)
        require(contains(after,plan['patch'] or plan['create']),'Check CRM result')
        with db:
            event(db,key,'applied','Verified in CRM',created,dict(before=plan['before'],after=after))
    except (ValueError,CRMError) as exc:
        code = getattr(exc,'code',0)
        if not code or code>=500:
            reconcile(db,crm,key)
        else:
            state = 'partial' if created else 'pending' if code in (401,403) else 'blocked' if code==404 else 'failed'
            with db:
                event(db,key,state,str(exc),created,dict(code=code))
    return entry(db,key)

