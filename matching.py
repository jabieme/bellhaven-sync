"""Deterministic matching. No network or storage."""
import re
from difflib import SequenceMatcher
from directory import canonical,digest,name_key,street_key,phone,require
from adapter import FIELDS

def billed(a):
    return a['lifetime_revenue']>0 and a['outstanding_ar']>0

def history(a):
    return bool(a['lifetime_revenue'] or a['outstanding_ar'])

def facility(a):
    return not (a['name'].casefold().endswith('(parent account)') or a['duplicate_of_account'] or a['chow_current_account'])

def score(c,a):
    left,right = name_key(c['name']),name_key(a['name'])
    x,y = set(left.split()),set(right.split())
    ratio = SequenceMatcher(None,left,right).ratio() if left else 0
    jac = len(x&y)/max(1,len(x|y))
    street = street_key(c.get('billing_street',''))
    address = bool(street and street==street_key(a['billing_street']) and c.get('billing_zip','')[:5]==a['billing_zip'][:5] and a['billing_zip'])
    return dict(id=a['account_id'],name=a['name'],parent=a['parent_name'],street=a['billing_street'],
                address=address,ratio=ratio,jaccard=jac,score=max(ratio,jac),name_key=right,street_key=street_key(a['billing_street']))

def match(rows,accounts,contacts,parent,complete=False,picks=None):
    claimed = set()
    results = []
    facilities = [a for a in accounts.values() if facility(a)]
    def rank(a):
        return (a['parent_id']!=parent,not history(a),a['billing_street']!=c.get('billing_street'),
                -sum(bool(a[k]) for k in FIELDS+['note']),a['account_id'])

    def propose(kind,a,patch=None,note='',create=None):
        aid = a.get('account_id','')
        patch = dict(patch or {})
        if note:
            if note not in a['note'].splitlines():
                patch['note'] = (a['note']+'\n' if a['note'] else '')+note
        changes = {k:[a.get(k,''),v] for k,v in patch.items() if a.get(k)!=v}
        if not changes and note:
            return
        admins = [r['name'].casefold() for r in contacts if r['account_id']==aid and r['is_active']
                  and r['title'].casefold()=='administrator']
        admin = c.get('administrator','').casefold()
        evidence = dict(rule=rule,candidates=scores[:3],cluster=[x['account_id'] for x in cluster],
                        primary=cluster[0]['account_id'] if cluster else '',
                        admin=admin in admins if admin and admins else None,
                        phone=phone(a.get('phone',''))==c['phone'] if c.get('phone') and a.get('phone') else None,
                        contacts=sum(r['account_id']==aid for r in contacts))
        slug = c.get('slug','')
        identity = [kind,slug,aid,changes,create]
        if kind in ('CHECK_LOCATION','CHECK_CARE'):
            identity.append([c.get('billing_city'),c.get('billing_state'),c.get('care'),
                             a['billing_street'],a['billing_city'],a['billing_state'],a['care_type']])
        if kind=='AMBIGUOUS':
            identity.append(scores[:3])
        if kind=='CHOW':
            identity.append(a['name'])
        key = digest(canonical(identity).encode())[:20]
        results.append(dict(key=key,kind=kind,slug=slug,aid=aid,changes=changes,create=create,
                            site={k:v for k,v in c.items() if k!='administrator'},evidence=evidence,
                            confidence='low' if kind in ('AMBIGUOUS','CHECK_LOCATION','CHECK_CARE') else 'medium' if note or kind=='CREATE' else 'high'))

    for c in sorted(rows,key=lambda r:r['slug']):
        candidates = [a for a in facilities if all(c[k].casefold()==a[k].casefold() for k in ('billing_state','billing_city'))]
        scores = sorted([score(c,a) for a in candidates],key=lambda r:(-r['score'],r['id']))
        cluster = [accounts[s['id']] for s in scores if s['address']]
        rule = 'Street and ZIP'
        pick = (picks or {}).get(c['slug'])
        if not cluster and pick and pick in [s['id'] for s in scores[:3]]:
            rule,cluster = 'Reviewer selection',[accounts[pick]]
        elif not cluster and scores and scores[0]['score']>=.60:
            top = scores[0]['score']
            ties = [s for s in scores if s['score']==top]
            if top<.90 or (len(ties)==1 and len(scores)>1 and top-scores[1]['score']<.15):
                rule = 'Uncertain name'
                claimed.update(s['id'] for s in scores[:3])
                propose('AMBIGUOUS',{})
                continue
            rule = 'Name'
            cluster = [accounts[s['id']] for s in ties]
        create = {k:c[k] for k in FIELDS if c.get(k)}
        create.update(parent_id=parent,status='Active')
        if not cluster:
            elsewhere = [a for a in facilities if a not in candidates and name_key(a['name'])==name_key(c['name'])]
            if elsewhere:
                rule = 'Same name in a different city or state. Verify identity before changing or creating an account.'
                scores = [score(c,a) for a in elsewhere]
                for a in elsewhere:
                    claimed.add(a['account_id'])
                    propose('CHECK_LOCATION',a)
                continue
            rule = 'No qualifying candidate'
            propose('CREATE',{},create=create)
            continue
        cluster.sort(key=rank)
        primary = cluster[0]
        ids = {a['account_id'] for a in cluster}
        require(not ids&claimed,'Overlapping community matches need manual review')
        claimed.update(ids)
        patch = {k:v for k,v in create.items() if k!='phone' and v!=primary[k]}
        if street_key(create.get('billing_street',''))==street_key(primary['billing_street']):
            patch.pop('billing_street',None)
        if create.get('billing_zip','')[:5]==primary['billing_zip'][:5]:
            patch.pop('billing_zip',None)
        if primary['parent_id']!=parent and billed(primary):
            propose('CHOW',primary,{'chow_current_account':'NEW'},create=create)
        elif primary['parent_id']!=parent:
            propose('REPARENT',primary,patch)
        else:
            propose('UPDATE_FIELDS' if patch else 'CONFIRMED',primary,patch)
        original_rule = rule
        if not c.get('billing_street') and re.match(r'^\s*(?:p\.?\s*o\.?|post office)\s*box\b',primary['billing_street'],re.I):
            rule = 'CRM uses a PO box. Verify the physical street address on the detail page.'
            propose('CHECK_LOCATION',primary)
        if c.get('care') and not c.get('care_type'):
            rule = 'Multiple or unmapped services. Check which single CRM care type applies.'
            propose('CHECK_CARE',primary)
        rule = original_rule
        for a in cluster[1:]:
            target = primary['account_id']
            if primary['parent_id']!=parent:
                # Recompute secondary links once the survivor is under Bellhaven.
                continue
            if not history(a):
                propose('MARK_DUPLICATE',a,dict(duplicate_of_account=target,status='Inactive'),
                        'Duplicate of '+target+' in the Bellhaven directory.')
            elif a['parent_id']!=parent and billed(a) and rule=='Street and ZIP':
                propose('CHOW_LINK',a,dict(chow_current_account=target))
            else:
                propose('SAME_ADDRESS_OTHER_PARENT',a,dict(status='Needs Review'),
                        'Possible duplicate with billing history. Review alongside '+target+'.')
    if complete:
        c,scores,cluster,rule = {},[],[],'Absent from complete directory'
        for a in sorted(facilities,key=lambda a:a['account_id']):
            if a['parent_id']==parent and a['account_id'] not in claimed:
                propose('NOT_ON_SITE',a,dict(status='Needs Review'),'Not listed in the complete Bellhaven directory. Verify ownership.')
    return results

