"""CRM boundary. No redirects, proxy credentials or automatic write retries."""
import json
import os
import re
from urllib import request, error
from http.client import HTTPException
from directory import canonical, digest, require, NoRedirect

LIVE = 'https://analyst-assessment-production.up.railway.app/api/v1'
FIELDS = 'name billing_street billing_city billing_state billing_zip care_type status phone'.split()
ACCOUNT = FIELDS+'account_id parent_id parent_name chow_current_account duplicate_of_account note updated_at'.split()
CONTACT = 'contact_id account_id name title'.split()
LINKS = ('parent_id','chow_current_account','duplicate_of_account')

def valid_id(x):
    return isinstance(x,str) and bool(re.fullmatch('[A-Z0-9]{18}',x))

def validate(row,kind):
    account = kind=='accounts'
    fields = ACCOUNT if account else CONTACT
    require(isinstance(row,dict) and all(isinstance(row.get(k),str) for k in fields),'Invalid CRM text fields')
    require(valid_id(row['account_id']) and row['name'].strip(),'Invalid account reference or empty name')
    if account:
        for k in LINKS:
            require(not row[k] or valid_id(row[k]) and row[k]!=row['account_id'],'Invalid CRM link')
        require(row['status'] in ('Active','Inactive','Needs Review'),'Invalid status')
        require(type(row.get('created_by_candidate')) is bool,'Invalid creation flag')
        for k in ('lifetime_revenue','outstanding_ar'):
            require(type(row.get(k)) is int and row[k]>=0,'Invalid CRM money')
        return {k:row[k] for k in ACCOUNT+['lifetime_revenue','outstanding_ar','created_by_candidate']}
    require(valid_id(row['contact_id']) and type(row.get('is_active')) is bool,'Invalid contact')
    return {k:row[k] for k in CONTACT+['is_active']}

def manifest(folder,files):
    lines = [digest(p.read_bytes())+'  '+p.name for p in sorted(files)]
    (folder/'SHA256SUMS').write_text('\n'.join(lines)+'\n',encoding='utf8')

def verify(folder):
    paths = []
    for line in (folder/'SHA256SUMS').read_text().splitlines():
        h,f = line.split()
        f = f.lstrip('*')
        require(re.fullmatch(r'[a-zA-Z0-9_./-]+',f) and '..' not in f and not f.startswith('/'),'Invalid manifest')
        path = folder/f
        require(path.resolve().is_relative_to(folder.resolve()) and digest(path.read_bytes())==h,'Checksum mismatch')
        paths.append(path)
    require(paths,'Empty manifest')
    return paths

def collect(pages,kind):
    result = {}
    n = 0
    for n,page in enumerate(pages,1):
        require(type(page.get('total')) is int and page['total']>=0 and page.get('page')==n and
                isinstance(page.get('data'),list),'Bad CRM pagination')
        if n==1:
            total = page['total']
        require(total==page['total'],'CRM total changed')
        for raw in page['data']:
            row = validate(raw,kind)
            key = row[kind[:-1]+'_id']
            require(key not in result,'Duplicate CRM id')
            result[key] = row
    require(n and len(result)==total,'Incomplete CRM snapshot')
    return result

def load_snapshot(folder,parent):
    files = verify(folder)
    def load(kind):
        group = [f for f in files if re.fullmatch(kind+r'_p\d+\.json',f.name)]
        require(group,'Missing snapshot pages')
        return collect((json.loads((folder/f'{kind}_p{i}.json').read_bytes()) for i in range(1,len(group)+1)
                        if folder/f'{kind}_p{i}.json' in group),kind)
    accounts,contacts = load('accounts'),load('contacts')
    require(parent in accounts and 'bellhaven' in accounts[parent]['name'].casefold() and
            not accounts[parent]['parent_id'],'Check Bellhaven parent')
    require(all(c['account_id'] in accounts for c in contacts.values()),'Orphan contact')
    return accounts,list(contacts.values())

class CRMError(Exception):
    def __init__(self,code,message):
        self.code = code
        super().__init__(message)

def windows_token(path):
    """Decrypt a Windows current-user DPAPI blob without a plaintext file."""
    import ctypes as ct
    from ctypes import wintypes as wt
    class Blob(ct.Structure):
        _fields_ = [('size',wt.DWORD),('data',ct.c_void_p)]
    data = bytes.fromhex(path.read_text(encoding='ascii').strip())
    raw = ct.create_string_buffer(data)
    source = Blob(len(data),ct.addressof(raw))
    out = Blob()
    if not ct.windll.crypt32.CryptUnprotectData(ct.byref(source),None,None,None,None,1,ct.byref(out)):
        raise ValueError('Cannot unlock the local CRM key under this Windows account')
    try:
        return ct.string_at(out.data,out.size).decode('utf-16-le')
    finally:
        ct.memset(out.data,0,out.size)
        ct.windll.kernel32.LocalFree(ct.c_void_p(out.data))

class CRM:
    def __init__(self,config,credential=None):
        self.base,self.label,self.parent = config['base_url'],config['label'],config['bellhaven_parent_id']
        require((self.label,self.base,config['token_env'])==('LIVE',LIVE,'BELLHAVEN_CRM_TOKEN')
                and valid_id(self.parent),'Check the CRM settings and parent ID')
        self.enabled = config.get('requests_enabled') is True
        self.can_write = self.enabled and config.get('writes_enabled') is True
        self.windows_https = self.label=='LIVE' and os.name=='nt' and config.get('windows_https') is True
        if self.label=='LIVE' and credential and credential.is_file() and os.name=='nt':
            self.token = windows_token(credential)
        else:
            self.token = os.getenv(config['token_env'],'').strip()
        require(len(self.token)>=16 and self.token.isascii() and self.token.isprintable()
                and not any(x.isspace() for x in self.token),'Invalid or missing CRM key')
        self.opener = request.build_opener(request.ProxyHandler({}),NoRedirect())

    def _authorize(self,req):
        require(req.full_url.startswith(LIVE+'/'),'Unexpected CRM destination')
        req.add_unredirected_header('Authorization','Bearer '+self.token)

    def check_method(self,method,url,data):
        require(self.enabled,'CRM requests are disabled')
        if method=='GET' and data is None:
            return
        accounts = self.base+'/accounts'
        require(self.can_write and data and (
            (method=='POST' and url==accounts) or
            (method=='PATCH' and url.startswith(accounts+'/') and valid_id(url[len(accounts)+1:]))),
            'Only approved account changes are permitted')

    def _read(self,req):
        self.check_method(req.get_method(),req.full_url,req.data)
        self._authorize(req)
        if self.windows_https:
            return self._windows_exchange(req)
        try:
            with self.opener.open(req,timeout=12) as resp:
                return resp.status,json.loads(resp.read(4000000))
        except error.HTTPError as e:
            msg = {401:'Check the CRM token',403:'Check the CRM token',404:'Record not found'}.get(e.code,'CRM HTTP '+str(e.code))
            if e.code==422:
                try:
                    details = json.loads(e.read(8192))['detail']
                    msg = 'Rejected: '+'; '.join(str(d['loc'][-1])+' '+str(d['msg']) for d in details)[:300]
                except (TypeError,ValueError,KeyError,IndexError):
                    msg = 'CRM rejected the request'
            raise CRMError(e.code,msg.replace(self.token,'[hidden]')) from None
        except (OSError,HTTPException,ValueError):
            raise CRMError(0,'CRM unreachable or response unreadable') from None

    def _curl_input(self,data):
        # Keep both the secret and the account fields out of process arguments.
        lines = ['header = '+json.dumps('Authorization: Bearer '+self.token)]
        if data is not None:
            lines.extend(['header = "Content-Type: application/json"',
                          'data-raw = '+json.dumps(data.decode('utf8'),ensure_ascii=False)])
        return ('\n'.join(lines)+'\n').encode('utf8')

    def _windows_exchange(self,req):
        """Use Windows TLS validation without redirects or automatic retries."""
        import subprocess
        require(req.full_url.startswith(LIVE+'/'),'Unexpected CRM destination')
        self.check_method(req.get_method(),req.full_url,req.data)
        exe = os.path.join(os.environ['SystemRoot'],'System32','curl.exe')
        try:
            result = subprocess.run([exe,'-q','-sS','--proto','=https','--max-time','15',
                '--max-filesize','4000000','--config','-','--request',req.get_method(),
                '--write-out','\n%{http_code}',req.full_url],
                input=self._curl_input(req.data),
                capture_output=True,timeout=20)
            if result.returncode:
                raise CRMError(0,'CRM HTTPS connection failed')
            body,_,code = result.stdout.rpartition(b'\n')
            if code not in (b'200',b'201'):
                raise CRMError(int(code),'CRM returned HTTP '+str(int(code)))
            return int(code),json.loads(body)
        except (OSError,ValueError,subprocess.TimeoutExpired):
            raise CRMError(0,'CRM unavailable or response unreadable') from None

    def get(self,path):
        return self._read(request.Request(self.base+path))[1]

    def account(self,aid):
        require(valid_id(aid),'Invalid account id')
        row = validate(self.get('/accounts/'+aid),'accounts')
        require(row['account_id']==aid,'Unexpected account')
        return row

    def pages(self,kind):
        seen = 0
        for i in range(1,10001):
            page = self.get(f'/{kind}?page={i}&page_size=50')
            require(isinstance(page,dict) and isinstance(page.get('data'),list) and
                    type(page.get('total')) is int,'Invalid CRM response')
            page['data'] = [validate(r,kind) for r in page['data']]
            yield page
            seen += len(page['data'])
            if seen>=page['total']:
                return
            require(page['data'],'Missing page')
        raise ValueError('CRM paging limit')

    def snapshot(self,folder):
        folder.mkdir(parents=True)
        for kind in ['accounts','contacts']:
            collect(self.pages_to_disk(folder,kind),kind)
        manifest(folder,folder.glob('*.json'))
        return load_snapshot(folder,self.parent)

    def pages_to_disk(self,folder,kind):
        for n,page in enumerate(self.pages(kind),1):
            (folder/f'{kind}_p{n}.json').write_bytes(canonical(page).encode())
            yield page

