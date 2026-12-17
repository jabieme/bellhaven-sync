"""Directory parser and bounded, optional public-site reader."""
import hashlib
import json
import re
import time
import os
import subprocess
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib import request, error, robotparser
from urllib.parse import urlsplit

STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
AGENT = "community-directory-scraper/0.1"

def require(valid, message):
    if not valid:
        raise ValueError(message)

def digest(data):
    return hashlib.sha256(data).hexdigest()

def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'))

def name_key(value):
    value = re.sub(r'[^\w]+', ' ', value.casefold().replace('&',' and '))
    value = re.sub(r'\bhealth care\b', 'healthcare', value)
    mapping = {'rehab':'rehabilitation', 'centre':'center'}
    return ' '.join(mapping.get(w,w) for w in value.split() if w not in ('the','of','at','and'))

def street_key(value):
    words = re.split(r'\s+(?:suite\b|ste\b|unit\b|#)',value.casefold())[0]
    mapping = dict(zip('street avenue road boulevard drive lane highway parkway court place circle terrace north south east west northeast southwest northwest southeast pk'.split(),
                       'st ave rd blvd dr ln hwy pkwy ct pl cir ter n s e w ne sw nw se pike'.split()))
    return ' '.join(mapping.get(w,w) for w in re.findall(r'\w+',words))

def phone(value):
    digits = re.sub(r'\D','',value)
    return digits[-10:] if re.fullmatch(r'1?\d{10}',digits) else ''

class Node:
    def __init__(self, tag, attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []

    def find(self, tag, cls=None):
        for n in self.children:
            if isinstance(n,Node):
                if n.tag == tag and (not cls or cls in n.attrs.get('class','').split()):
                    yield n
                yield from n.find(tag,cls)

    def one(self,tag,cls=None):
        nodes = list(self.find(tag,cls))
        require(len(nodes)==1,'Missing or repeated '+(cls or tag))
        return nodes[0]

    def raw(self):
        return '\n' if self.tag=='br' else ''.join(n if isinstance(n,str) else n.raw() for n in self.children)

    def text(self):
        return ' '.join(self.raw().split())

class Tree(HTMLParser):
    def __init__(self,html):
        super().__init__()
        self.root = Node('root')
        self.stack = [self.root]
        self.feed(html)
        self.close()

    def handle_starttag(self,tag,attrs):
        node = Node(tag,attrs)
        self.stack[-1].children.append(node)
        if tag not in 'br meta input img link hr source wbr area base col embed track param'.split():
            require(len(self.stack)<100,'HTML too deep')
            self.stack.append(node)

    def handle_endtag(self,tag):
        for i in range(len(self.stack)-1,0,-1):
            if self.stack[i].tag==tag:
                del self.stack[i:]
                break

    def handle_data(self,data):
        self.stack[-1].children.append(data)

def badges(n):
    return sorted({b.text() for b in n.find('span','badge') if b.text()})

def listing(html,base=''):
    root = Tree(html).root
    header = re.search(r'Page (\d+) of (\d+) · (\d+) communities listed',root.text())
    require(header,'Unexpected directory header')
    page,pages,count = map(int,header.groups())
    require(1<=page<=pages<=500 and 0<count<=10000,'Invalid directory totals')
    cards = []
    for card in root.find('div','card'):
        a = card.one('h3').one('a')
        href = a.attrs.get('href','')
        if base:
            href = href.removeprefix(base+'/') if href.startswith(base+'/') else href
            if href.startswith('communities/'):
                href = '/'+href
        require(re.fullmatch(r'/communities/[a-z0-9]+(?:-[a-z0-9]+)*',href),'Unsafe community link')
        city,st = card.one('div','city').text().rsplit(', ',1)
        require(st in STATES and city and a.text() and badges(card),'Invalid listing')
        cards.append(dict(slug=href.split('/')[-1],source=base+href,name=a.text(),billing_city=city,
                          billing_state=st,care=badges(card)))
    links = [a.attrs.get('href','') for p in root.find('div','pager') for a in p.find('a')
             if a.text().casefold().startswith('next')]
    target = '/communities?page='+str(page+1)
    if links:
        require(page<pages and len(links)==1 and links[0] in {target,base+target,target[12:]},'Invalid next link')
    require(cards,'Empty listing')
    return page,pages,count,cards,target if links else None

def detail(html):
    root = Tree(html).root
    dl = root.one('dl','detail')
    labels,values = list(dl.find('dt')),list(dl.find('dd'))
    require(len(labels)==len(values),'Malformed detail')
    fields = {k.text():v for k,v in zip(labels,values)}
    require('Address' in fields and len(fields)==len(labels),'Missing address or repeated field')
    lines = [' '.join(x.split()) for x in fields['Address'].raw().splitlines() if x.strip()]
    require(len(lines) in (2,3),'Malformed address')
    m = re.fullmatch(r'([^,]+),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)',lines[-1])
    require(m and m[2] in STATES,'Malformed city or ZIP')
    tel = fields.get('Phone',Node('dd')).text()
    issues = ['UNKNOWN_LABEL' for k in fields if k not in ('Address','Phone','Administrator','Care Offerings')]
    if tel and not phone(tel):
        issues.append('INVALID_PHONE')
    return dict(name=root.one('h1').text(),billing_street=lines[0],street2=lines[1] if len(lines)==3 else '',
                billing_city=m[1],billing_state=m[2],billing_zip=m[3],phone=phone(tel),
                administrator=fields.get('Administrator',Node('dd')).text(),
                notice=' '.join(n.text() for n in root.find('div','notice')),
                care=badges(fields.get('Care Offerings',Node('dd'))),issues=issues)

class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None

class Fetch:
    def __init__(self,config,folder):
        self.base = config['base_url']
        require(re.fullmatch(r'https://[A-Za-z0-9.-]+',self.base),'Configure the authorized website origin first')
        self.delay = max(2,config['delay'])
        self.folder = folder
        self.last = 0
        self.windows_https = os.name=='nt' and config.get('windows_https',False)
        self.opener = request.build_opener(request.ProxyHandler({}),NoRedirect())
        self.robots = robotparser.RobotFileParser()
        self.robots.parse(self.read('/robots.txt','robots.txt').splitlines())

    def download(self,url):
        if self.windows_https:
            # Use Windows certificate validation. No redirects, cookies or curl config.
            exe = os.path.join(os.environ['SystemRoot'],'System32','curl.exe')
            r = subprocess.run([exe,'-q','-sS','--proto','=https','--max-time','15',
                '--max-filesize','2000000','-A',AGENT,'-w','\n%{http_code} %{content_type}',url],
                capture_output=True,timeout=20)
            if r.returncode:
                raise error.URLError('HTTPS request failed')
            data,_,info = r.stdout.rpartition(b'\n')
            code,_,mime = info.partition(b' ')
            if code!=b'200':
                raise error.HTTPError(url,int(code),'HTTP error',{},None)
            return data,mime.decode().split(';')[0].strip()
        req = request.Request(url,headers={'User-Agent':AGENT})
        with self.opener.open(req,timeout=15) as response:
            return response.read(2000001),response.headers.get_content_type()

    def read(self,path,filename):
        url = self.base+path
        require(path=='/robots.txt' or self.robots.can_fetch(AGENT,url),'Disallowed by robots.txt')
        for attempt in range(3):
            time.sleep(max(0,self.last+self.delay-time.monotonic()))
            self.last = time.monotonic()
            try:
                data,mime = self.download(url)
                require(mime==('text/plain' if path=='/robots.txt' else 'text/html'),'Unexpected content type')
                require(len(data)<=2000000,'Page too large')
                (self.folder/filename).write_bytes(data)
                with (self.folder/'requests.jsonl').open('a') as log:
                    print(canonical([path,200,len(data),round((time.monotonic()-self.last)*1000)]),file=log)
                return data.decode('utf-8')
            except (error.URLError,TimeoutError) as exc:
                if path=='/robots.txt' and getattr(exc,'code',None)==404:
                    return ''
                if attempt==2 or isinstance(exc,error.HTTPError) and exc.code!=429 and exc.code<500:
                    raise ValueError('Directory unavailable') from None
                after = getattr(exc,'headers',{}).get('Retry-After','0')
                wait = int(after) if after.isdigit() else parsedate_to_datetime(after).timestamp()-time.time()
                require(wait<=120,'Retry later')
                time.sleep(max(2**(attempt+1),wait))

def scrape(read,care,base='',partial=False,details=None,saved_pages=1):
    rows = {}
    warnings = []
    page = 1
    while True:
        path = '/communities'+('' if page==1 else '?page='+str(page))
        number,pages,count,cards,nxt = listing(read(path,f'listing_page{page}.html'),base)
        if page==1:
            expected = pages,count
        require(number==page and expected==(pages,count),'Pagination changed')
        for c in cards:
            require(c['slug'] not in rows,'Repeated slug')
            rows[c['slug']] = c
        if page==pages or (partial and page==saved_pages):
            break
        if not nxt:
            warnings.append('MISSING_NEXT')
        page += 1
    require((partial and page<pages) or len(rows)==count,'Incomplete listing')
    for slug,c in sorted(rows.items()):
        c['issues'] = []
        if not partial or slug in (details or {}):
            filename = details[slug] if partial else 'detail_'+slug+'.html'
            d = detail(read('/communities/'+slug,filename))
            for k in ('name','billing_city','billing_state'):
                require(c[k].casefold()==d[k].casefold(),'Listing/detail mismatch')
            d['care'] = sorted(set(c['care']+d['care']))
            c.update(d)
        mapped = {care.get(x) for x in c['care']}
        if len(mapped)==1 and None not in mapped:
            c['care_type'] = mapped.pop()
        else:
            c['issues'].append('MULTIPLE_CARE_TYPES' if None not in mapped else 'UNMAPPED_CARE_TYPE')
        c['name_key'] = name_key(c['name'])
        c['street_key'] = street_key(c.get('billing_street',''))
        warnings.extend(c['issues'])
    return list(rows.values()),dict(pages=page,expected_pages=pages,expected=count,found=len(rows),
                                  listing_complete=page==pages and len(rows)==count,details=sum(bool(c.get("billing_street")) for c in rows.values()),
                                  complete=not partial,issues=warnings)

