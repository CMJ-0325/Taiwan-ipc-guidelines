"""Taiwan IPC index. Public CDC sources only. Template follows at end."""
from pathlib import Path
from datetime import datetime,timezone,timedelta
from urllib.parse import urljoin,urlsplit
import hashlib,json,re,time,os
import requests,pymupdf
from bs4 import BeautifulSoup

def load(name,default):
    p=Path(name)
    return json.loads(p.read_text('utf8')) if p.exists() else default

def safe(u):
    return u.startswith('https://') and (urlsplit(u).hostname or '').endswith('.cdc.gov.tw')

def get(url,headers=None):
    for _ in range(6):
        if not safe(url):raise ValueError('Unexpected domain')
        time.sleep(.45)
        r=requests.get(url,headers=headers or {},allow_redirects=False,timeout=(10,35))
        if r.is_redirect:
            url=urljoin(url,r.headers['Location']);continue
        r.raise_for_status()
        return r
    raise ValueError('Redirect loop')

def detail(o):
    if o['u'] in o['f']:return None,set(),{}
    r=get(o['u'])
    soup=BeautifulSoup(r.content,'html.parser',from_encoding='utf-8')
    m=re.search(r'最後更新日期\s*[:：]?\s*(\d{4})\s*[/.-]\s*(\d+)\s*[/.-]\s*(\d+)',soup.get_text(' ',strip=True))
    date='-'.join(x.zfill(2) for x in m.groups()) if m else None
    # Start at this article's own title or attachment heading, after global navigation.
    def compact(value):
        return re.sub(r'\s+', '', value)
    headings=soup.find_all(['h1','h2','h3','h4','h5','h6'])
    article=next((n for n in headings if compact(n.get_text())==compact(o['t'])),None)
    anchor=article or next((n for n in headings if compact(n.get_text())=='附件'),None)
    if anchor is None:
        anchor=next((n.parent for n in soup.find_all(string=lambda t:t and t.strip()=='附件')),None)
    if anchor is None:raise ValueError('無法定位指引正文或附件區')
    from bs4 import Tag,NavigableString
    links=set()
    attachments={}
    for n in anchor.next_elements:
        if isinstance(n,NavigableString):
            if '最後更新日期' in n or n.strip()=='網站導覽':break
            continue
        if not isinstance(n,Tag):continue
        if n.name in ('footer','nav') or n.get('role')=='contentinfo':break
        if n.name!='a' or not n.get('href') or n.find_parent(['header','nav','footer','aside']):continue
        url=urljoin(r.url,n['href']).split('#')[0]
        if not safe(url):continue
        links.add(url)
        path=urlsplit(url).path.lower()
        if '/file/get' not in path and not re.search(r'\.(pdf|docx?|odt|pptx?|odp|xlsx?|ods|zip|jpg|jpeg|png|ai)$',path):continue
        label=n.get_text(' ',strip=True) or n.get('title','')
        if not label and n.img:label=n.img.get('alt','')
        label=re.sub(r'[（(]另開新視窗[）)]','',label).strip()
        if len(label)>len(attachments.get(url,'')):attachments[url]=label[:240]
    return date,links,attachments


from html.parser import HTMLParser
class Viewer(HTMLParser):
    def __init__(self,base):
        super().__init__()
        self.base=base
        self.urls=[]
    def handle_starttag(self,tag,attrs):
        key={'a':'href','iframe':'src','object':'data','embed':'src'}.get(tag)
        value=dict(attrs).get(key)
        if not key or not value:return
        u=urljoin(self.base,value).split('#')[0]
        if safe(u) and urlsplit(u).path.lower().endswith('.pdf') and u not in self.urls:
            self.urls.append(u)

def fetch_pdf(url,old,force):
    def request(v):
        h={}
        if not force and old.get('target',url)==v:
            if old.get('etag'):h['If-None-Match']=old['etag']
            if old.get('modified'):h['If-Modified-Since']=old['modified']
        return get(v,h)
    urls=[url]
    if url.startswith('https://wwwap.cdc.gov.tw/Uploads/'):
        urls.append(url.replace('wwwap.cdc.gov.tw','www.cdc.gov.tw',1))
    error='no attachment'
    for v in urls:
        try:
            r=request(v)
            if r.status_code==304 or b'%PDF-' in r.content[:1024]:return r,v
            view=Viewer(r.url)
            view.feed(r.content.decode('utf8','replace'))
            if len(view.urls)!=1:raise ValueError(f'Viewer PDF links={len(view.urls)}; {r.headers.get("Content-Type")}')
            target=view.urls[0]
            r=request(target)
            if r.status_code==304 or b'%PDF-' in r.content[:1024]:return r,target
            raise ValueError('Viewer link returned non-PDF')
        except Exception as ex:error=str(ex)
    raise ValueError(error)

from pathlib import Path
import hashlib,zipfile,io
PDFDIR=Path('site/pdf')
def previous(old):
    repo=os.getenv('GITHUB_REPOSITORY','')
    if not repo or not re.fullmatch('[0-9a-f]{64}',old.get('sha','')) or not old.get('lines'):return None
    owner,name=repo.split('/')
    try:
        r=requests.get(f"https://{owner.lower()}.github.io/{name}/pdf/{old['sha']}.pdf",timeout=(6,30))
        if r.ok and hashlib.sha256(r.content).hexdigest()==old['sha']:return r.content
    except requests.RequestException:pass
    return None

def viewer():
    try:
        version='5.4.624'
        r=requests.get(f'https://github.com/mozilla/pdf.js/releases/download/v{version}/pdfjs-{version}-dist.zip',timeout=60)
        r.raise_for_status()
        dest=Path('site/reader')
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            for f in z.namelist():
                if '..' in Path(f).parts or f.startswith('/') or f.endswith(('.pdf','/')):continue
                if f.startswith(('web/','build/','LICENSE')):z.extract(f,dest)
        return (dest/'web/viewer.html').exists()
    except Exception as ex:
        print('::warning::PDF viewer fallback',ex);return False

def contains_table(page):
    # Check structure only on pages already flagged by text extraction.
    for strategy in ('lines', 'text'):
        options={'strategy':strategy}
        if strategy=='text':
            options.update(min_words_vertical=3,min_words_horizontal=2)
        try:
            for table in page.find_tables(**options).tables:
                if table.row_count>=2 and table.col_count>=2:
                    return True
        except (RuntimeError, ValueError, AttributeError) as error:
            print('Table check, page',page.number+1,str(error)[:100])
    return False

def cdc_brand(site):
    from bs4 import BeautifulSoup
    homepage='https://www.cdc.gov.tw/'
    candidates=[]
    try:
        response=get(homepage)
        soup=BeautifulSoup(response.content,'html.parser')
        for img in soup.select('header img, .logo img, h1 img, img[src*="logo"], img[src*="Logo"]'):
            label=' '.join([img.get('alt',''),img.get('src',''),img.get('title','')]).lower()
            if '疾病管制署' in label or 'logo' in label:
                candidates.append(urljoin(response.url,img.get('src','')))
        for icon in soup.select('link[rel~="icon"][href]'):
            candidates.append(urljoin(response.url,icon['href']))
    except requests.RequestException:
        pass
    candidates.append(homepage+'favicon.ico')
    for candidate in dict.fromkeys(candidates):
        if not safe(candidate):continue
        try:
            resp=get(candidate)
            b=resp.content
            ext=next((ext for magic,ext in [(b'\x89PNG','png'),(b'GIF8','gif'),(b'\xff\xd8','jpg'),(b'\x00\x00\x01\x00','ico')] if b.startswith(magic)),None)
            if not ext and b'<svg' in b[:1024]:ext='svg'
            if ext:
                name='taiwan-cdc.'+ext
                (site/name).write_bytes(b)
                return name
        except (requests.RequestException,ValueError):
            continue
    print('::warning::CDC header image unavailable; using official site icon')
    return homepage+'favicon.ico'

def index(url,old,force):
    PDFDIR.mkdir(parents=True,exist_ok=True)
    prior=previous(old)
    if prior:(PDFDIR/(old['sha']+'.pdf')).write_bytes(prior)
    r,target=fetch_pdf(url,old,force or not prior)
    if r.status_code==304 and prior and (not old.get('missing') or old.get('tableChecked')):return old,'unchanged'
    if r.status_code==304:b=prior
    else:b=r.content
    digest=hashlib.sha256(b).hexdigest()
    if old.get('sha')==digest and old.get('lines') and (not old.get('missing') or old.get('tableChecked')):
        (PDFDIR/(digest+'.pdf')).write_bytes(b)
        return old,'unchanged'
    pages=[];lines=[];blank=set()
    with pymupdf.open(stream=b,filetype='pdf') as doc:
        for page in doc:
            pages.append(page.get_text('text',sort=True))
            if not re.search('[一-鿿A-Za-z]',pages[-1]):
                if page.get_image_info():
                    blank.add(len(pages))
                pix=page.get_pixmap(matrix=pymupdf.Matrix(.5,.5),colorspace=pymupdf.csGRAY,alpha=False)
                if min(pix.samples,default=255)>=250:blank.add(len(pages))
            page_text=pages[-1]
            flagged=not re.search('[一-鿿A-Za-z]',page_text) or page_text.count('�')>len(page_text)*.05
            if flagged and len(pages) not in blank and contains_table(page):
                blank.add(len(pages))
            rows=[]
            for block in page.get_text('dict',flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES,sort=True)['blocks']:
                for line in block.get('lines',[]):
                    text=''.join(span['text'] for span in line['spans']).strip()
                    if text:rows.append([text,round(line['bbox'][1])])
            lines.append(rows)
    missing=[n for n,p in enumerate(pages,1) if n not in blank and (not re.search('[一-鿿A-Za-z]',p) or p.count('�')>len(p)*.05)]
    if not pages or len(missing)==len(pages):raise ValueError('No usable text')
    if missing and old and not old.get('missing'):raise ValueError('Incomplete replacement')
    (PDFDIR/(digest+'.pdf')).write_bytes(b)
    return dict(sha=digest,pages=pages,missing=missing,lines=lines,visualChecked=True,tableChecked=True,target=target,etag=r.headers.get('ETag'),modified=r.headers.get('Last-Modified')),('updated' if old else 'new')

def asset_identity(url, cache):
    """Identify identical non-PDF attachments; never merge on a filename alone."""
    saved=cache.get(url,{})
    headers={}
    if saved.get('etag'):headers['If-None-Match']=saved['etag']
    if saved.get('modified'):headers['If-Modified-Since']=saved['modified']
    try:
        response=get(url,headers)
        if response.status_code==304:return saved.get('sha',url)
        media=response.headers.get('Content-Type','').lower()
        if 'html' in media or response.content.lstrip().startswith(b'<'):
            page=BeautifulSoup(response.content,'html.parser')
            candidates=set()
            for a in page.select('a[href]'):
                target=urljoin(response.url,a['href']).split('#')[0]
                if safe(target) and '/uploads/' in urlsplit(target).path.lower():
                    candidates.add(target)
            if len(candidates)!=1:return url
            target=candidates.pop()
            if target==url:return url
            response=get(target)
            if 'html' in response.headers.get('Content-Type','').lower():return target
            return hashlib.sha256(response.content).hexdigest() if response.content else target
        if not response.content:return url
        sha=hashlib.sha256(response.content).hexdigest()
        cache[url]=dict(sha=sha,etag=response.headers.get('ETag'),modified=response.headers.get('Last-Modified'))
        return sha
    except Exception:return url

def headings(rec):
    # Match only numbered headings printed in the document, retaining true page offsets.
    candidates={}
    for pn,rows in enumerate(rec.get('lines',[])):
        for idx,(raw,y) in enumerate(rows):
            t=re.sub(r'\s+','',raw)
            if re.fullmatch(r'[一二三四五六七八九十百零〇壹貳參肆伍陸柒捌玖拾0-9０-９]{1,5}、?',t) and idx+1<len(rows):
                t+=re.sub(r'\s+','',rows[idx+1][0])
            m=re.fullmatch(r'([一二三四五六七八九十百零〇壹貳參肆伍陸柒捌玖拾0-9０-９]{1,5})、(.{1,64})',t)
            if not m or re.search(r'[。；！？]|[.…·]{2,}|\.{2,}',t):continue
            title=m[2].rstrip('：:')
            if not title or not re.search('[一-鿿A-Za-z]',title):continue
            key=m[1]+'、'+title
            if key not in candidates:candidates[key]=[key,pn,y]
    return list(candidates.values())


def main(template):
    data=json.JSONDecoder().raw_decode(template.split('const data=',1)[1])[0]
    assert len(data)==33 and sum(len(o['f']) for o in data)==49
    state=load('state.json',{'files':{},'dates':{}})
    files=state['files'];history=load('history.json',[])
    stamp=datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')
    events=[];bad=[];review=[]
    for o in data:
        metadata=state.setdefault('articleFilesV2',{}).get(str(o['i']),{})
        source_is_file=o['u'] in o['f']
        reason=''
        date=state['dates'].get(str(o['i']),o['d']);change=False
        try:
            new,links,fresh=detail(o)
            if not source_is_file:
                metadata=fresh
                state['articleFilesV2'][str(o['i'])]=metadata
            if new and new!=date:
                events.append([o['t'],date+' → '+new]);date=new;change=True
            reason='；'.join(filter(None,[
                ('此項直接連至檔案，沒有獨立更新日期' if source_is_file else '官網頁面未辨識到更新日期') if not new and not source_is_file else '',
                '既有附件網址未在專頁找到，請核對是否換版' if not source_is_file and any(u not in links for u in o['f']) else ''
            ]))
        except Exception as ex:reason='專頁讀取失敗：'+str(ex)[:160]
        if reason:review.append(o['t'])
        o['reason']=reason
        o['attachments']=metadata
        for url,label in metadata.items():
            if url not in o['f'] and ('.pdf' in label.lower() or urlsplit(url).path.lower().endswith('.pdf')):
                o['f'].append(url)
        state['dates'][str(o['i'])]=date;o['d']=date
        o['review']=o['t'] in review
        o["partial"]=[]
        for j,u in enumerate(o['f']):
            name=o['t']+' #'+str(j+1)
            try:
                rec,status=index(u,files.get(u,{}),change)
                files[u]=rec
                if status!='unchanged':events.append([name,status,rec['sha']])
            except Exception as ex:
                bad.append(u);events.append([name,'retained' if u in files else 'unavailable',str(ex)[:160]])
                print('::warning::',name,str(ex)[:160])
            if not source_is_file and files.get(u,{}).get('missing'):
                nums=files[u]['missing']
                o['partial'].append('#'+str(j+1)+' · '+str(len(nums))+' 頁待核對')
                events.append([name,'partial',nums])
        o['slots']=[]
        originals=o['f']
        unique=[]; seen=set()
        for slot,url in enumerate(originals):
            entry=files.get(url,{})
            identity=entry.get('sha') or entry.get('target') or url
            if identity in seen:
                metadata.pop(url,None)
                continue
            seen.add(identity);unique.append(url);o['slots'].append(slot)
        extra_seen=set(seen)
        extras=state.setdefault('assetValidators',{})
        for url in dict.fromkeys([*o.get('words',{}).values(),*metadata]):
            if url in originals:continue
            identity=asset_identity(url,extras)
            if identity in extra_seen:
                metadata.pop(url,None)
                o['words']={k:v for k,v in o.get('words',{}).items() if v!=url}
            extra_seen.add(identity)
        o['f']=unique
        o['bad']=any(u in bad for u in o['f'])
    active={url for o in data for url in o['f']}
    files={url:rec for url,rec in files.items() if url in active}
    state['files']=files
    state.pop('attachmentNames',None)
    live_shas={rec['sha']+'.pdf' for rec in files.values()}
    for pdf in PDFDIR.glob('*.pdf'):
        if pdf.name not in live_shas:pdf.unlink()
    partial=sum(bool(o['partial']) for o in data)
    ready=sum(all(u in files for u in o['f']) for o in data)
    history.append(dict(time=stamp,complete=ready,failed=len(bad),review=review,events=events))
    for name,val in [('state.json',state),('history.json',history)]:
        Path(name).write_text(json.dumps(val,ensure_ascii=False,indent=1),'utf8')
    site=Path('site');site.mkdir(exist_ok=True)
    (site/'history.json').write_bytes(Path('history.json').read_bytes())
    def js(x):return json.dumps(x,ensure_ascii=False).replace('<',chr(92)+'u003c')
    start=template.index('const data=')+len('const data=')
    end=start+json.JSONDecoder().raw_decode(template[start:])[1]
    html=template[:start]+js(data)+template[end:]
    html=html.replace('/*INDEX*/{}',js({u:dict(heads=headings(v),pages=v['pages'],lines=v.get('lines',[]),path='pdf/'+v['sha']+'.pdf' if (PDFDIR/(v['sha']+'.pdf')).exists() else '') for u,v in files.items()}),1)
    html=html.replace('const corpus=',"const direct="+js({u:v.get('target',u) for u,v in files.items()})+";const corpus=",1)
    audit=[dict(title=o['t'],files=[dict(url=url,headings=headings(files.get(url,{}))) for url in o['f']]) for o in data]
    (site/'chapters.json').write_text(json.dumps(audit,ensure_ascii=False,indent=1),'utf8')
    count=len(audit[0]['files'][0]['headings'])
    print('Nipah headings:',count,audit[0]['files'][0]['headings'])
    if count!=11:print('::warning::Nipah heading count differs from 11; review chapters.json')
    html=html.replace('CDC_BRAND_IMAGE',cdc_brand(site))
    ok=viewer()
    html=html.replace('const viewerReady=false','const viewerReady='+js(ok))
    summary=f'{stamp} UTC+8 ｜ {ready}/33 已收錄（含舊版及部分頁面）｜ {partial} 項文字不全｜ {len(bad)} 附件異常 ｜ {len(review)} 項待核對'
    summary+=' ｜ PDF.js' if ok else ' ｜ 原生閱讀器（僅定位頁碼）'
    html=html.replace('SYNC_STATUS',summary)
    (site/'index.html').write_text(html,'utf8')
    print(summary)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf8') as f:print(summary,file=f)

TEMPLATE = '<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>院感指引索引 · IPC Guide</title>\n<style>\n*{box-sizing:border-box}body{margin:0;color:#203844;background:hsl(var(--h) 48% 95%);font:16px/1.55 system-ui,"Microsoft JhengHei",sans-serif;--ink:hsl(var(--h) 46% 29%);--p:hsl(var(--h) 60% 89%)}main{width:min(1190px,94%);margin:auto;padding-bottom:50px}svg{position:fixed;inset:0;width:100%;height:100%;z-index:-1;color:var(--ink)}header,.row,.actions,.bar{display:flex;align-items:center;gap:9px;flex-wrap:wrap}header{padding:22px 0;justify-content:space-between}b{color:var(--ink)}button,select,input,a{font:inherit;color:inherit}button,select,a{cursor:pointer;border:1px solid #233e501d;background:#ffffffba;border-radius:12px;padding:8px 13px;text-decoration:none;font-size:14px}button:hover,a:hover,select:hover{border-color:var(--ink)}.on,.pdf{background:var(--ink);color:white}section,article,aside{background:rgba(255,255,255,var(--alpha));border:1px solid #ffffffab;box-shadow:0 6px 24px #1a364309;border-radius:21px}section{padding:clamp(18px,3vw,38px);position:relative;overflow:hidden}h1{font-size:clamp(25px,4vw,42px);margin:4px 0 8px;letter-spacing:.02em}small,footer,.muted{color:#4b626c;font-size:13px}input[type=search]{width:100%;background:white;border:1px solid #b9cccf;padding:15px 18px;border-radius:14px;margin:16px 0 12px}input[type=range]{width:85px;accent-color:var(--ink)}.layout{display:grid;grid-template-columns:255px 1fr;gap:22px;margin-top:24px}aside{align-self:start;padding:15px;position:sticky;top:10px}aside button{width:100%;text-align:left;display:flex;justify-content:space-between;align-items:center;padding:12px 9px;border:0;background:transparent;margin:3px 0;gap:7px}aside button:hover{box-shadow:inset 0 0 0 1px var(--ink)}aside b{display:block;padding:6px 9px}#cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}.bar{justify-content:space-between;margin-bottom:13px}article{padding:20px;display:flex;flex-direction:column;gap:10px}article .row{justify-content:space-between}h2{font-size:18px;margin:0;line-height:1.55}article small{margin-top:auto;padding-top:5px}.chip{background:var(--p);color:var(--ink);border-radius:8px;font-size:13px;padding:4px 8px;font-weight:600}.star{font-size:22px;padding:0 7px;border:none;background:transparent;color:var(--ink)}.actions{gap:6px}.actions a{padding:7px 10px}footer{margin:24px 0}summary{cursor:pointer}details{margin-top:12px}#note{margin-top:10px;font-size:14px}.mark{display:inline-grid;place-items:center;background:var(--ink);color:white;width:33px;height:33px;border-radius:11px;margin-right:8px;font-size:21px} @media(max-width:970px){.layout{display:block}aside{position:static;margin-bottom:16px}aside button{display:inline-flex;width:auto;border:1px solid #2342;margin:3px}}@media(max-width:700px){#cards{grid-template-columns:1fr}header{padding:12px 0}.row{gap:5px}button,select{padding:7px 9px}aside button{font-size:13px}article{padding:16px}}@media print{header,section,aside,.bar,.star,svg{display:none}.layout{display:block}article{break-inside:avoid}}\n.dual{display:grid;grid-template-columns:1fr 1fr;gap:15px;margin-top:18px}.dual input[type=search]{margin:5px 0}#choices{margin:9px 0 16px}#cards.wide{grid-template-columns:1fr}.hit{border-top:1px solid #97b3bb;padding-top:12px}.excerpt p{white-space:pre-wrap}.excerpt{margin:14px 0;line-height:1.8;overflow-wrap:anywhere}.pick{font-size:13px;margin-top:16px}.pick input{display:block;max-width:100%}mark{background:#ffedac}body{background:#edf2f4}svg{pointer-events:none}@media(max-width:700px){.dual{grid-template-columns:1fr}}#reader{padding:14px;margin-top:15px;scroll-margin-top:6px}#reader iframe{width:100%;height:75vh;border:0;display:block}#reader .tools{margin:8px 0}#jump{min-width:0;flex:1}#closepdf{margin-left:auto}#alertpdf{color:#923c1b}#paper{background:#e0e7ed}header{background:#fff;border-radius:20px;margin:18px 0;padding:12px 18px;box-shadow:0 4px 25px #1839370a}header>b{letter-spacing:.09em;background:#153f43;color:#fff;padding:7px 15px 7px 7px;border-radius:13px}.mark{background:#daf4e9;color:#164b43}header select,header button{background:#f2f6f6}main{width:min(1290px,94%)}main>section:first-of-type{background:linear-gradient(115deg,#fff 48%,#f1fbfa 100%);padding:clamp(18px,3vw,40px)}#kicker{letter-spacing:.13em;font-size:12px}h1{letter-spacing:-.02em;font-weight:750}#desc{color:#536974;font-size:15px}.dual{margin-top:24px}.dual label{font-size:14px}.dual input[type=search]{font-size:16px;border-color:#bfd2d4;padding:16px;box-shadow:0 4px 12px #23434706}.dual input:focus{outline:3px solid var(--p);border-color:var(--ink)}.layout{grid-template-columns:290px 1fr;gap:20px}.bar{background:#ffffffed;padding:10px 15px;border-radius:15px}aside{background:white}aside button{font-size:14px;min-height:49px}aside strong{font-variant-numeric:tabular-nums}.actions{padding-top:9px;border-top:1px solid #dfe9e9}.actions a:last-child{margin-left:auto;border:0;color:var(--ink)}article{background:#fffffff7;padding:21px;gap:13px;border-radius:17px}article:hover{box-shadow:0 7px 26px #112f3c14}.chip{font-size:12px;letter-spacing:.025em}h2{font-size:19px}h3{font-size:14px;margin:6px 0 0;color:var(--ink)}.isolation{grid-column:1/-1}.file{display:flex;align-items:center;gap:7px;border-bottom:1px solid #dae5e5;padding-bottom:6px}.file button{flex:1;text-align:left;border:0;background:transparent;padding:5px 0}.file button:hover{text-decoration:underline}.file a{padding:4px 9px}.chapter{width:100%;margin-top:10px}.chaptername{border:none;background:transparent;font-weight:700;color:var(--ink);padding:6px 0}.toc{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,265px),1fr));gap:6px}.toc button{display:flex;text-align:left;justify-content:space-between;gap:8px;align-items:center}.toc small{white-space:nowrap;color:#627981}.toc button:hover,.file a:hover{background:var(--p)}#choices{max-height:340px;overflow:auto;display:block}#choices:empty{display:none}footer{background:#fff;padding:18px;border-radius:14px}footer details{padding:4px}footer summary{color:var(--ink)}#reader{background:white}.on{background:var(--ink)}@media(max-width:970px){.layout{display:block}aside button{min-height:36px}}@media(max-width:640px){header{gap:12px}header .row{font-size:12px}article{padding:15px}.dual{gap:8px}.bar{padding:12px}.bar button,.bar select{font-size:13px}}\n#cards{display:flex;flex-direction:column;align-items:stretch;gap:12px}#cards article{height:auto;min-height:0;align-self:stretch;flex:none}#cards article small{margin-top:0;padding-top:0}#cards .file{min-height:0}.layout{align-items:start}\nbody{font-size:1rem;padding-bottom:4rem}.brand{display:inline-flex;align-items:center;gap:.85rem;padding:.4rem .85rem;background:white;border:1px solid #d7e4e0;border-radius:.8rem}.brand a{display:flex;align-items:center;border:0;background:white;padding:0}.brand img{height:2.75rem;width:auto;max-width:clamp(75px,16vw,205px);object-fit:contain}.brand b{border-left:1px solid #c6d8d5;padding-left:.9rem;font-size:1rem;letter-spacing:.1em;color:#164d46}.brand span{color:#638f82}.fonts{display:flex;align-items:center;gap:.35rem;color:#415b60}\nh1{font-size:clamp(1.75rem,3vw,2.7rem)}h2{font-size:1.2rem}h3{font-size:1rem}small,.muted,footer,#glass,#kicker{font-size:.85rem}.bar button,.bar select,.row select,button,select,a,.chip,aside button,.file button,.file a,.dual label,.fonts,.actions a,#alertpdf{font-size:.95rem}\n#desc,.dual input[type=search],#reader h2{font-size:1rem}\n#backTop{position:fixed;left:max(.75rem,env(safe-area-inset-left));bottom:max(.8rem,env(safe-area-inset-bottom));z-index:8;color:#fff;background:#164d46;border:1px solid #fff9;box-shadow:0 3px 12px #19333133;padding:.6rem .95rem;border-radius:2rem}\nmain{width:min(1600px,96%)}.layout{display:grid;grid-template-columns:clamp(215px,19vw,300px) minmax(0,1fr);align-items:start}.reading{min-width:0}.layout aside{position:sticky;top:.75rem;max-height:calc(100vh - 5rem);overflow:auto}.layout aside button{display:flex;width:100%;margin:.15rem 0;text-align:left}.reading #reader{margin:0 0 1rem;scroll-margin-top:.75rem}.reading #reader iframe{height:clamp(420px,77vh,1050px)}\n#choices{max-height:min(52vh,38rem);scrollbar-gutter:stable}.chapter{margin:1rem 0}.chaptername{font-size:1.12rem;text-align:left}.toc{grid-template-columns:repeat(2,minmax(0,1fr));gap:.42rem .65rem}.toc button{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;text-align:left;min-height:3.25rem;padding:.68rem .85rem;border-radius:.65rem}.entryTitle{font-size:1.1rem;line-height:1.48;font-weight:550;overflow-wrap:anywhere}.toc small{font-size:.88rem;font-variant-numeric:tabular-nums;white-space:nowrap;text-align:right;color:#315853}\n@media(max-width:870px){header{gap:.65rem}.layout{grid-template-columns:clamp(155px,25vw,200px) minmax(0,1fr);gap:.65rem}.toc{grid-template-columns:minmax(0,1fr)}}\n@media(max-width:640px){.layout{display:block}.layout aside{position:sticky;z-index:3;top:0;padding:.3rem;display:flex;gap:.2rem;overflow-x:auto;background:white;border-radius:.5rem;max-height:4rem}.layout aside b{display:none}.layout aside button{white-space:nowrap;width:auto;min-width:max-content;margin:0;gap:.3rem}.reading #reader{scroll-margin-top:4rem}.brand img{height:2.15rem}#jump{max-width:100%}.reading #reader iframe{height:68vh}}\n@media print{#backTop{display:none}}\n</style><body style="--h:171;--alpha:.89"><svg viewBox="0 0 1400 900" preserveAspectRatio="xMidYMid slice" aria-hidden="true"><defs><linearGradient id="sky" x2="0" y2="1"><stop stop-color="var(--p)"/><stop offset=".58" stop-color="#fff1da"/><stop offset="1" stop-color="var(--p)"/></linearGradient></defs><rect width="1400" height="900" fill="url(#sky)"/><circle cx="1150" cy="194" r="103" fill="#fff9dc"/><g fill="currentColor"><path opacity=".13" d="M0 490L220 240 408 428 530 344 810 516 1120 332 1260 403 1400 250V900H0Z"/><path opacity=".18" d="M0 360Q230 550 500 539T1000 484T1400 402V900H0Z"/><path opacity=".23" d="M0 512Q420 790 890 610T1400 580V900H0Z"/></g><path fill="#fff" opacity=".53" d="M0 676Q750 615 1400 708V900H0Z"/><path fill="currentColor" opacity=".25" d="M0 659Q290 730 480 900H0ZM1400 700Q1130 780 1030 900H1400Z"/></svg>\n<main><header><div class="brand"><a href="https://www.cdc.gov.tw/" title="衛生福利部疾病管制署"><img src="CDC_BRAND_IMAGE" alt="臺灣疾病管制署"></a><b>IPC <span>/</span> TAIWAN</b></div><div class="row"><label class="fonts"><span id="fontname"></span><select id="fontSize"></select></label><select id="theme"></select><label class="row"><small id="glass"></small><input type="range" id="alpha" min="0" max="100" value="72"></label><button id="lang"></button></div></header>\n<section><b id="kicker"></b><h1 id="title" tabindex="-1"></h1><div id="desc"></div><div class="dual"><label><b id="one"></b><input type="search" id="q" list="names"></label><label><b id="two"></b><input type="search" id="q2" list="suggest"></label></div><datalist id="names"></datalist><datalist id="suggest"></datalist><div class="row" id="choices"></div></section><div class="layout"><aside id="cats"></aside><div class="reading"><section id="reader" hidden></section><div class="bar"><b id="count" aria-live="polite"></b><div class="row"><button id="fav"></button><select id="sort"></select><button id="reset"></button></div></div><div id="cards"></div></div></div><footer id="foot"></footer></main><button id="backTop" type="button"></button><script>\nconst data=[{"t": "醫療機構因應立百病毒感染症感染管制建議", "d": "2026-04-02", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=TGtcz7wpj7C4hBJqNtSxbA", "f": ["https://www.cdc.gov.tw/File/Get/Kal5yiCAF_LJDvZ_F4BFmA"], "i": 0, "c": 3, "e": "Nipah virus infection", "k": "立百 NiV", "z": "疑似個案照護", "a": "Suspected case care"}, {"t": "醫療機構因應M痘感染管制措施指引", "d": "2025-10-22", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=px3_Frv4LJ1V4YYosK_gtQ", "f": ["https://www.cdc.gov.tw/File/Get/3QJ2CmgL9fn61rBMf_L4cw"], "i": 1, "c": 3, "e": "Mpox", "k": "猴痘 MPXV monkeypox", "z": "接診與隔離", "a": "Intake and isolation"}, {"t": "醫療機構環境清潔消毒感染管制措施指引", "d": "2024-12-26", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=G_STO4jRE7dbiVH-5jSzjA", "f": ["https://www.cdc.gov.tw/File/Get/B6GhQixi65p_T_RkAhVnjw"], "i": 2, "c": 1, "e": "Environmental cleaning and disinfection", "k": "清消 病室 清潔人員", "z": "病室清潔與消毒", "a": "Room disinfection"}, {"t": "發熱伴血小板減少綜合症感染管制措施指引", "d": "2020-04-16", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=n2l2XPyO3q_WD9O93iHAMA", "f": ["https://www.cdc.gov.tw/File/Get/qMqT5G-sxIu7AiVCQDmR_w"], "i": 3, "c": 3, "e": "Severe fever with thrombocytopenia syndrome", "k": "SFTS 血小板低下", "z": "疑似個案照護", "a": "Suspected case care"}, {"t": "醫療(事)機構隔離措施建議", "d": "2026-10-08", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=ukLxah02zG5lbcVVVO_FbA", "f": ["https://www.cdc.gov.tw/File/Get/BvZ_LTKTFrdRU0Wb0mciKQ", "https://www.cdc.gov.tw/File/Get/9fiF2FGAFDSc-q7eZQBGSA", "https://www.cdc.gov.tw/File/Get/UkDqa8d82VrARq-kJwrNEA", "https://www.cdc.gov.tw/File/Get/6gspfZjXTuat_5_mjELH1g", "https://www.cdc.gov.tw/File/Get/sdocGv-s0KEfM6omCf92jw", "https://www.cdc.gov.tw/File/Get/7cowJbYReT1t8s3YpUA16w", "https://www.cdc.gov.tw/File/Get/Z3nYZ37iqBuNsOtVzWbKjg", "https://www.cdc.gov.tw/File/Get/b4Itr8K6gRKFrkcz_nUHDQ", "https://www.cdc.gov.tw/File/Get/uzbK68WwNZEPqCF1PI5FcA"], "i": 4, "c": 1, "e": "Isolation in healthcare facilities", "k": "隔離病房 安全注射 分流", "z": "選擇隔離措施", "a": "Choosing precautions", "words": {"3": "https://www.cdc.gov.tw/File/Get/9HetsWZPwYDOODy2O8wbDw", "4": "https://www.cdc.gov.tw/File/Get/4SHMj7-8evBXiv223l9VdQ"}}, {"t": "醫療照護機構季節性流感感染管制措施指引", "d": "2020-01-16", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=d-urGfcm1hQdeuAQNU2tYg", "f": ["https://www.cdc.gov.tw/File/Get/7MVzAsuLAr-FK9LGb9eYOA", "https://www.cdc.gov.tw/File/Get/GrBw_fH5IDVrZb68u9E1Ug"], "i": 5, "c": 3, "e": "Seasonal influenza", "k": "流感 influenza flu 醫護人員", "z": "疫情防疫查檢", "a": "Outbreak checklist"}, {"t": "醫療照護工作人員預防接種建議", "d": "2025-07-24", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=AljHSg6MRxQKv6GUIWKEng", "f": ["https://www.cdc.gov.tw/File/Get/g6fzHW5cxAA-1uM4HwnsjA"], "i": 6, "c": 2, "e": "Vaccination for healthcare workers", "k": "醫護人員 員工 疫苗 打疫苗 職業健康", "z": "檢視員工接種需求", "a": "Staff vaccination review"}, {"t": "精神醫療機構感染管制措施指引", "d": "2019-10-01", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=rlfDgA0mcw5d0bQ-avA0Ow", "f": ["https://www.cdc.gov.tw/File/Get/3m2Wns56s8hShM2ocWerPA"], "i": 7, "c": 4, "e": "Psychiatric facilities", "k": "精神科 身心科 病房", "z": "精神科病房防護", "a": "Psychiatric ward safety"}, {"t": "醫療機構新生兒與嬰兒照護單位感染管制措施指引", "d": "2023-12-19", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=ZoHL9rfFuGiLFfPq5RwHCw", "f": ["https://www.cdc.gov.tw/File/Get/s_luZFKlTvUdRxCM71LTgg"], "i": 8, "c": 4, "e": "Neonatal and infant care units", "k": "NICU 嬰兒室 兒科", "z": "新生兒照護防護", "a": "Neonatal care safety"}, {"t": "侵入性醫療感染管制作業建議", "d": "2018-06-11", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=kcHbTBTUDtZ4ipBwFkxWrQ", "f": ["https://www.cdc.gov.tw/File/Get/zU0XmtHMMFU6spKavk_vZw", "https://www.cdc.gov.tw/File/Get/Bycf0K9KfHGlJXVz_EVFVA"], "i": 9, "c": 5, "e": "Invasive procedures", "k": "導管 三管 bundle CLABSI CAUTI VAP 組合式照護", "z": "查閱處置照護組合", "a": "Care bundles"}, {"t": "新版醫療照護相關感染監測定義", "d": "2026-04-17", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=popWLaCWcalDpLY4ZW_t_g", "f": ["https://www.cdc.gov.tw/File/Get/vaCzISfjhsSg_7siqy44CQ"], "i": 10, "c": 5, "e": "Healthcare-associated infection surveillance definitions", "k": "HAI THAS 院感 感管師", "z": "核對監測收案定義", "a": "Surveillance criteria"}, {"t": "門診感染管制措施指引", "d": "2017-11-06", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=Zn3s0GJ4-kkaApL6VsS-WQ", "f": ["https://www.cdc.gov.tw/File/Get/u33hQYSZYjlCIh8mLhLNvg"], "i": 11, "c": 4, "e": "Outpatient clinics", "k": "門診 候診 分流", "z": "門診接診防護", "a": "Outpatient intake"}, {"t": "環境清潔品質管理工具", "d": "2017-10-31", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=_VHwZRBUzL6C0H4Y8oglNQ", "f": ["https://www.cdc.gov.tw/File/Get/zEUuCzdDd4HucQc-vspVLQ"], "i": 12, "c": 1, "e": "Cleaning quality tools", "k": "清潔人員 稽核 自我檢查", "z": "清潔品質自評", "a": "Cleaning audit"}, {"t": "醫療機構血液透析感染管制措施指引", "d": "2017-01-10", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=CcqxAW8x9bvdiegv7qWG2Q", "f": ["https://www.cdc.gov.tw/Uploads/380a8d23-d5e2-4bfb-8eb0-c826d1b1b7bc.pdf"], "i": 13, "c": 4, "e": "Hemodialysis", "k": "洗腎 HD 血透 透析室", "z": "透析照護防護", "a": "Dialysis care safety"}, {"t": "醫療機構因應新型A型流感感染管制措施指引", "d": "2023-11-28", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=zzQCmILN99Le9aPh6cXUyQ", "f": ["https://www.cdc.gov.tw/File/Get/5rNHXKujsvC8UECM-InJqg", "https://www.cdc.gov.tw/File/Get/bmbIJ8-tdTgtCBdi5-DGeQ", "https://www.cdc.gov.tw/File/Get/HtgaZTfif6oSgM3FEEL58Q"], "i": 14, "c": 3, "e": "Novel influenza A", "k": "禽流感 門急診 救護 轉送", "z": "接診與病人運送", "a": "Intake and transport"}, {"t": "醫療機構燒燙傷病人感染管制措施指引", "d": "2015-07-09", "u": "https://www.cdc.gov.tw/File/Get?q=66HT6AZdVjKmPmyJ9OclbHFUzvvmnM4ybAPObokj5FGGdKT--aUl4R7cdrUc6URu-bVX1Ro7z6Dg6R1hkVxTdKEUcNEHEc8iCdotJM7oKZqTiMBHCneUtMPFs_deiFL5MSU4SYxhQYqogBhOb8U-2mcwuJ4GJ-_Q1pDq3-wEhJg", "f": ["https://www.cdc.gov.tw/File/Get?q=66HT6AZdVjKmPmyJ9OclbHFUzvvmnM4ybAPObokj5FGGdKT--aUl4R7cdrUc6URu-bVX1Ro7z6Dg6R1hkVxTdKEUcNEHEc8iCdotJM7oKZqTiMBHCneUtMPFs_deiFL5MSU4SYxhQYqogBhOb8U-2mcwuJ4GJ-_Q1pDq3-wEhJg"], "i": 15, "c": 4, "e": "Burn care", "k": "燒傷 燙傷 傷口", "z": "燒傷病人照護", "a": "Burn patient care"}, {"t": "中東呼吸症候群冠狀病毒感染症之感染管制指引", "d": "2026-07-30", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=K_ncaDj7qusIGJgfJX2Nvw", "f": ["https://www.cdc.gov.tw/File/Get/UrN5jeoN93tilexYWGk1Qw", "https://www.cdc.gov.tw/File/Get/YMcjEUfBau70cMcDYk8g_Q", "https://www.cdc.gov.tw/File/Get/-DQ0WESQbWCbVG8Aaf7rBA"], "i": 16, "c": 3, "e": "Middle East respiratory syndrome", "k": "MERS MERS-CoV 門急診 救護 轉送", "z": "接診與病人運送", "a": "Intake and transport"}, {"t": "牙科感染管制措施指引", "d": "2015-04-30", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=e3oXMFhfti5Z82gGWZff3w", "f": ["https://www.cdc.gov.tw/File/Get/r3WaXl30jh7xCM2dlbflpw"], "i": 17, "c": 4, "e": "Dental care", "k": "牙醫 口腔 牙科診所", "z": "牙科診療防護", "a": "Dental procedure safety"}, {"t": "醫療機構因應伊波拉病毒感染及馬堡病毒出血熱之感染管制措施", "d": "2026-09-10", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=GqhCz9WPDor5OYUbraM4wA", "f": ["https://www.cdc.gov.tw/File/Get/-i0pAaEDiFrWGsKZjrKDlg"], "i": 18, "c": 3, "e": "Ebola and Marburg virus diseases", "k": "EVD MVD 出血熱 醫護人員", "z": "個案照護與整備", "a": "Case care and readiness"}, {"t": "醫療機構因應疥瘡感染管制措施指引", "d": "2023-10-26", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=qrxwRG2b8o-7KGtGngC3Nw", "f": ["https://www.cdc.gov.tw/File/Get/AS9J2bX8AkvKduaPxsEp-Q", "https://www.cdc.gov.tw/File/Get/5BgDfujbOWypcR7D8zf57Q"], "i": 19, "c": 3, "e": "Scabies", "k": "疥蟎 群聚 查檢表", "z": "個案照護與查檢", "a": "Care checklist"}, {"t": "醫療機構感染管制手冊彙編", "d": "2014-06-17", "u": "https://www.cdc.gov.tw/File/Get?q=66HT6AZdVjKmPmyJ9OclbCxllsiOu9sdAJhisiQBW_91SnzEqMyjleUeUVR3byEeXWV-EIziCXiFKgHVYTfHTeGjYIZpUt8g8--7fewllWiGTyTRu_brmZ4ucen1xsVz4X5uDhwInEuBby3nj5yGGcT91XOBWlJ5kzpfxsDew7Q", "f": ["https://www.cdc.gov.tw/File/Get?q=66HT6AZdVjKmPmyJ9OclbCxllsiOu9sdAJhisiQBW_91SnzEqMyjleUeUVR3byEeXWV-EIziCXiFKgHVYTfHTeGjYIZpUt8g8--7fewllWiGTyTRu_brmZ4ucen1xsVz4X5uDhwInEuBby3nj5yGGcT91XOBWlJ5kzpfxsDew7Q"], "i": 20, "c": 1, "e": "Infection control manual collection", "k": "彙編 手冊 感管師", "z": "查閱歷年手冊", "a": "Historical reference"}, {"t": "醫療事機構照護狂犬病例之感染管制指引", "d": "2013-08-20", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=8s2c7q8ckeYpLBUkpTXzYg", "f": ["https://www.cdc.gov.tw/File/Get/h5FrqSV2rkEWrTMkDzhkng"], "i": 21, "c": 3, "e": "Care of patients with rabies", "k": "狂犬病 rabies", "z": "病人照護防護", "a": "Patient care precautions"}, {"t": "個人防護裝備使用建議", "d": "2026-09-10", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=2_LQNoINv66A3OHJxbuK1w", "f": ["https://www.cdc.gov.tw/File/Get/ZpOEWHMAxxdfst-Sw6iOaA", "https://www.cdc.gov.tw/File/Get/cuA-gi1mxuXlrA1sYsB6Bg"], "i": 22, "c": 2, "e": "Personal protective equipment", "k": "PPE 防護衣 口罩 醫護人員 穿脫", "z": "穿戴與脫除", "a": "Donning and doffing"}, {"t": "扎傷及血液體液暴觸之感染控制措施指引", "d": "2021-03-15", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=GxJtkvDJWO_MbOgwyZui8w", "f": ["https://www.cdc.gov.tw/File/Get/TT-4QkNidaI41jSpoEIn2w"], "i": 23, "c": 2, "e": "Needlestick and blood or body fluid exposure", "k": "針扎 針刺 被針刺 針扎傷 血液噴濺 職業暴露 醫護人員 員工 暴露後 sharps", "z": "扎傷或體液暴露後處置", "a": "Post-exposure response"}, {"t": "因應諾羅病毒(Norovirus)感染管制措施指引專區", "d": "2013-07-23", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=V-5V-8KOO9vaRgaC7iXquQ", "f": ["https://www.cdc.gov.tw/File/Get/nFWUmCvpNjskP__WF28VlA"], "i": 24, "c": 3, "e": "Norovirus", "k": "諾羅 腹瀉 嘔吐 腸胃炎 群聚", "z": "病例照護與防護", "a": "Case precautions"}, {"t": "醫院退伍軍人菌環境檢測作業及其相關因應措施指引", "d": "2023-12-19", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=W36JKyMxXBF834rYWKd5sA", "f": ["https://wwwap.cdc.gov.tw/Uploads/f1d40ab9-b72d-4e8e-9f70-2f149773b9d2.pdf"], "i": 25, "c": 1, "e": "Legionella environmental testing", "k": "退伍軍人病 水系統 環境監測", "z": "環境檢測與異常因應", "a": "Testing and follow-up"}, {"t": "滅菌監測之感染控制措施指引", "d": "2013-07-23", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=ZohepWXCKj_wNTVtsib4QQ", "f": ["https://www.cdc.gov.tw/File/Get/nrIxHDfOwi26QkNt07B0zA"], "i": 26, "c": 1, "e": "Sterilization monitoring", "k": "器械 供應中心 消毒鍋", "z": "核對滅菌監測", "a": "Sterilization checks"}, {"t": "接觸傳染防護措施(Contact Precaution)", "d": "2013-07-23", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=J9UCiBrFurzohCnvm97vCw", "f": ["https://www.cdc.gov.tw/File/Get/V6BAIyU3qILcXA5X-2PenA"], "i": 27, "c": 1, "e": "Contact precautions", "k": "接觸隔離 手套", "z": "接觸防護", "a": "Contact safety"}, {"t": "空氣傳染防護措施(Airborne Precaution)", "d": "2013-07-23", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=l-SkVZNgBs7m7TaoZwPrnw", "f": ["https://www.cdc.gov.tw/File/Get/EB3Vyn58Q5mt1544HRnY4Q"], "i": 28, "c": 1, "e": "Airborne precautions", "k": "空氣隔離 負壓病房", "z": "空氣傳染防護", "a": "Airborne precautions"}, {"t": "飛沫傳染防護措施(Droplet Precaution)", "d": "2013-07-23", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=0agzlOLDjM0-gb1v_QRKXA", "f": ["https://www.cdc.gov.tw/File/Get/a7CZVQy71LElF78J_4QvYQ"], "i": 29, "c": 1, "e": "Droplet precautions", "k": "飛沫隔離 口罩", "z": "飛沫傳染防護", "a": "Droplet precautions"}, {"t": "標準防護措施(Standard Precaution)", "d": "2013-07-23", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=5LnnkyteBzyjkNhxRQ6_Pw", "f": ["https://www.cdc.gov.tw/File/Get/J6ukswfNDyoWEy_w1btTHg"], "i": 30, "c": 1, "e": "Standard precautions", "k": "手部衛生 洗手 醫護人員", "z": "所有病人的日常防護", "a": "Routine patient care"}, {"t": "醫療(事)機構因應重大院內感染群突發事件之感染控制措施指引", "d": "2013-07-23", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=0UzbK1md-J0M4y6wsT8xag", "f": ["https://www.cdc.gov.tw/File/Get/j9Plpxp5XWW-DqBBIBrBGA"], "i": 31, "c": 3, "e": "Major healthcare-associated outbreaks", "k": "群聚 群突發 院內感染 疫情 通報 感管師", "z": "院內群聚事件應變", "a": "Outbreak response"}, {"t": "醫療(事)機構商店街感染控制措施指引", "d": "2013-07-23", "u": "https://www.cdc.gov.tw/Category/ListContent/NO6oWHDwvVfwb2sbWzvHWQ?uaid=fq34xMwcUQMGIah4Ok1MLQ", "f": ["https://www.cdc.gov.tw/File/Get/LsJfHYA2kTsccvDqCnwVkg"], "i": 32, "c": 4, "e": "Hospital retail areas", "k": "美食街 餐廳 商店", "z": "院內公共空間防護", "a": "Public area safety"}];\nconst $=id=>document.getElementById(id),home=\'https://www.cdc.gov.tw/Category/ListPage/NO6oWHDwvVfwb2sbWzvHWQ\',read=(k,d)=>{try{return JSON.parse(localStorage.getItem(\'ipc33\'+k))??d}catch{return d}},save=(k,v)=>{try{localStorage.setItem(\'ipc33\'+k,JSON.stringify(v))}catch{}};\nlet en=read(\'en\',false),stars=read(\'stars\',[]),cat=0,mode=0,only=false,order=0,palette=read(\'scene\',0);\nconst T=(z,e)=>en?e:z,split=(z,e)=>T(z,e).split(\'|\'),categories=()=>split(\'全部指引|基礎防護與環境清消|工作人員健康與防護|特定病原體與群聚因應|特定場域與特殊科別|侵入性處置與感染監測\',\'All guidelines|Basic precautions & cleaning|Staff health & protection|Pathogens & outbreaks|Settings & specialties|Procedures & surveillance\');\nfunction theme(){\nlet j=palette,h=[177,20,151,202,223,32,189,265][j],s=document.querySelector(\'svg\');\ndocument.body.style.setProperty(\'--h\',h);document.body.style.setProperty(\'--alpha\',.94);s.style.opacity=1-$(\'alpha\').value/100;\nlet colors=[\'#abd8dd\',\'#ffae88\',\'#a4cabb\',\'#9fc8ea\',\'#12244e\',\'#efa865\',\'#65cbde\',\'#ab93cd\'],sea=[0,1,6].includes(j),sun=[1070,250,770,1130,230,1020,460,600][j];\ns.innerHTML=\'<defs><linearGradient id="sky" x2="0" y2="1"><stop stop-color="\'+colors[j]+\'"/><stop offset=".7" stop-color="\'+(j==4?\'#866997\':\'#fff1cb\')+\'"/></linearGradient></defs><rect width="1400" height="900" fill="url(#sky)"/><circle cx="\'+sun+\'" cy="175" r="86" fill="#fff6d4"/>\';\nif(j==4)for(let i=0;i<120;i++)s.innerHTML+=\'<circle fill="white" cx="\'+(i*317%1400)+\'" cy="\'+(i*i*73%440)+\'" r="1.8"/>\';\nfor(let l=0;l<4;l++){let d=\'M0 900\';for(let i=0;i<=1400;i+=10){let y=420+l*108+Math.sin(i/130+j+l)*87+Math.cos(i/67+l)*29;if([0,3,4].includes(j))y-=Math.abs((i%350)-175)*.95;d+=\' L\'+i+\' \'+y} s.innerHTML+=\'<path d="\'+d+\' L1400 900Z" fill="hsl(\'+h+\' 36% \'+(70-l*13)+\'%)"/>\'}\nif(sea){s.innerHTML+=\'<rect y="563" width="1400" height="337" fill="\'+(j===1?\'#bd8482\':\'#529eac\')+\'"/>\';for(let i=0;i<70;i++)s.innerHTML+=\'<rect x="\'+(i*287%1400)+\'" y="\'+(575+i*4.5)+\'" width="\'+(30+i%9*9)+\'" height="2" fill="#ffffff75"/>\'}\nif(j==2||j==3)for(let i=0;i<55;i++)s.innerHTML+=\'<path transform="translate(\'+i*27+\' \'+(670+75*Math.sin(i))+\') scale(\'+(1+i%4*.23)+\')" d="M0 -130L-42 0H42Z" fill="\'+(j==2?\'#24584c\':\'#e6f6ff\')+\'"/>\';\nsave(\'scene\',j);save(\'bgtrans\',$(\'alpha\').value)}\nconst opts=a=>a.map((v,i)=>\'<option value="\'+i+\'">\'+v+\'</option>\').join(\'\'),btn=(s,f,b=false)=>\'<button aria-pressed="\'+b+\'" class="\'+(b?\'on\':\'\')+\'" onclick="\'+f+\'">\'+s+\'</button>\',link=(u,t,c=\'\')=>\'<a rel="noopener noreferrer" target="_blank" class="\'+c+\'" href="\'+u+\'">\'+t+\'</a>\';\n\nconst synonyms=[\'病人分流 分流 檢傷 triage\',\'訪客管理 訪客 探病 探視 陪病 visitors visitor\',\'個人防護裝備 個人防護具 PPE\',\'隔離 isolation\',\'手部衛生 洗手 handhygiene\',\'病人運送 運送 轉送 transport\',\'針扎 扎傷 針刺\',\'環境清潔 清潔 cleaning\',\'消毒 disinfection\',\'口罩 mask\',\'疫苗 vaccine\',\'通報 reporting\',\'接觸者 contacts\'];\nlet ver=0,timer,lib;\nconst cache=new Map(),esc=s=>String(s).replaceAll(\'&\',\'&amp;\').replaceAll(\'<\',\'&lt;\').replaceAll(\'>\',\'&gt;\'),norm=s=>s.normalize(\'NFKC\').toLowerCase().replace(/\\s/g,\'\');\nfunction terms(s){let q=norm(s),g=synonyms.find(x=>x.toLowerCase().split(\' \').includes(q));return [...new Set([q,...(g?g.split(\' \').map(norm):[])])]}\nfunction hits(pages,q){\nlet result=[],keys=terms(q);\npages.forEach((p,n)=>{let flat=p,s=\'\',map=[];for(let j=0;j<p.length;j++){let v=norm(p[j]);s+=v;for(let l=0;l<v.length;l++)map.push(j)}\nfor(let key of keys){let at=s.indexOf(key);while(at>=0){if(!result.some(r=>r.n===n&&Math.abs(r.at-at)<95)){let raw=flat.slice(Math.max(0,map[at]-80),map[at]+180);result.push({n,at,raw,key})}at=s.indexOf(key,at+Math.max(key.length,1));if(result.length>=80)return}}});return result.sort((a,b)=>a.n-b.n||a.at-b.at)}\nconst viewerReady=false;const corpus=/*INDEX*/{};\nfunction rank(lines,q){\n let out=[],keys=terms(q).filter(Boolean);\n lines.forEach((page,n)=>{let seen=new Set();\n page.forEach(([txt,y],i)=>{\n let s=norm(txt),body=s.replace(/^([壹貳參肆伍陸柒捌玖拾一二三四五六七八九十百0-9.．、()第章節:：-])+/u,\'\').replace(/[：:。]+$/,\'\');\n let key=keys.find(k=>s.includes(k));if(!key)return;\n let toc=/[.…·]{2,}|[一-鿿]\\d+$/.test(s),score=(toc?100:0)+(body===key?0:body.startsWith(key)&&body.length<22?3:8)+(key===keys[0]?0:2);\n if(seen.has(y))return;seen.add(y);out.push({n,y,key,score})\n })});return out.sort((a,b)=>a.score-b.score||a.n-b.n||a.y-b.y)\n}\nfunction highlightInReader(frame, app, query, matched) {\n const win=frame.contentWindow, doc=win.document;\n if (!win.CSS?.highlights || !win.Highlight) return;\n const words=[...new Set([query,matched].map(norm).filter(Boolean))];\n if (!words.length) return;\n const css=doc.createElement(\'style\');\n css.textContent=\'::highlight(ipc-term){background-color:#ffe04a;color:#151515}\';\n doc.head.append(css);\n const marked=new win.Highlight();\n win.CSS.highlights.set(\'ipc-term\',marked);\n const painted=new WeakMap();\n function paint(layer) {\n   if(painted.has(layer))return;\n   const walker=doc.createTreeWalker(layer,win.NodeFilter.SHOW_TEXT);\n   let node,stream=\'\',map=[];\n   while(node=walker.nextNode()){\n     if(node.parentElement?.closest(\'.endOfContent,.markedContent [aria-hidden="true"]\'))continue;\n     for(let pos=0;pos<node.length;){\n       const ch=String.fromCodePoint(node.data.codePointAt(pos)),next=pos+ch.length,part=norm(ch);\n       stream+=part;\n       for(let k=0;k<part.length;k++)map.push([node,pos,next]);\n       pos=next;\n     }\n   }\n   if(!stream)return;\n   const ranges=[];\n   for(const word of words) {\n     let from=0,at;\n     while((at=stream.indexOf(word,from))>=0){\n       const [start,offset]=map[at], [end,,stop]=map[at+word.length-1];\n       const range=doc.createRange();\n       range.setStart(start,offset);range.setEnd(end,stop);\n       ranges.push(range);marked.add(range);from=at+word.length;\n     }\n   }\n   painted.set(layer,ranges)\n }\n function pageReady(ev){\n   const layer=app.pdfViewer.getPageView(ev.pageNumber-1)?.div.querySelector(\'.textLayer\');\n   if(layer){for(const range of painted.get(layer)||[])marked.delete(range);painted.delete(layer);paint(layer)}\n }\n app.eventBus.on(\'textlayerrendered\',pageReady);\n doc.querySelectorAll(\'.textLayer\').forEach(paint);\n}\n\nfunction lookup(rows,q,id){\n if(id!==ver||!rows.length)return;\n let all=[],absent=0;\n if(chosen&&rows.includes(chosen.o)){all.push({...chosen,doc:chosen.doc||{path:\'\'}})}\n else for(let o of rows)for(let [j,u] of o.f.entries()){\n let doc=corpus[u];if(!doc){absent++;continue}\n if(o.f.length>1&&norm(namesFor(o)[j]).includes(norm(q)))all.push({o,j,n:0,y:0,key:namesFor(o)[j],u,doc,score:-1});\n let found=rank(doc.lines,q);\n if(!found.length)found=hits(doc.pages,q).map(r=>({...r,score:20,y:0}));\n for(let r of found.slice(0,100))all.push({...r,o,u,j,doc});\n }\n all.sort((a,b)=>a.score-b.score);\n let area=$(\'reader\');area.hidden=false;\n if(!all.length){area.innerHTML=T(\'沒有找到相符章節。可改用較短的關鍵字，或查看下方官方附件。\',\'No matching section. Try a shorter term or open the source below.\')+(absent?\' · \'+absent+T(\' 份附件未建檔\',\' unavailable\'):\'\');return}\n area.innerHTML=\'<div class="row"><b id="doctitle"></b><button id="closepdf">\'+T(\'收合\',\'Close\')+\'</button></div><div class="row tools"><button id="prev">‹</button><select id="jump" aria-label="PDF matches"></select><button id="next">›</button><span id="original"></span></div><div id="alertpdf" class="muted"></div><div id="paper"></div>\';\n const title=r=>(en?r.o.e:r.o.t)+(r.o.f.length>1?\' · \'+namesFor(r.o)[r.j]:\'\');\n $(\'jump\').innerHTML=all.map((r,i)=>\'<option value="\'+i+\'">\'+(i+1)+\' / \'+all.length+\' · p.\'+(r.n+1)+\' · \'+esc(r.key)+\' · \'+esc(title(r))+\'</option>\').join(\'\');\n let pos=0;\n function show(k){\n pos=(k+all.length)%all.length;let r=all[pos],p=r.n+1;\n $(\'jump\').value=pos;$(\'doctitle\').textContent=title(r);\n $(\'original\').innerHTML=link((direct[r.u]||r.u)+\'#page=\'+p,T(\'官方原檔 ↗\',\'CDC PDF ↗\'));\n $(\'alertpdf\').textContent=(r.o.bad?T(\'同步異常，可能為舊版。\',\'Sync failed. Check the version. \'):\'\')+(r.o.partial.length?T(\'有部分頁面無文字。\',\'Some pages lack text. \'):\'\')+(!r.doc.path?T(\'使用官網備援，只定位頁碼。\',\'Source fallback: page only.\'):\'\');\n let frame=document.createElement(\'iframe\');frame.title=title(r);frame.allowFullscreen=true;\n const top=Math.max(0,Math.floor(r.y-25));\n frame.src=r.doc.path&&viewerReady?\'reader/web/viewer.html?file=\'+encodeURIComponent(\'../../\'+r.doc.path)+\'#page=\'+p+\'&zoom=page-width\':(r.doc.path||direct[r.u]||r.u)+\'#page=\'+p+\'&view=FitH\';\n if(r.doc.path&&viewerReady)frame.onload=async()=>{\n try{\n const app=frame.contentWindow.PDFViewerApplication;if(!app)return;\n await app.initializedPromise;\n if(!chosen||chosen.key)highlightInReader(frame,app,q,r.key);\n const move=()=>{\n if(!frame.isConnected||!app.pdfViewer.getPageView(p-1)?.pdfPage)return;\n const v=app.pdfViewer;v.currentScaleValue=\'page-width\';\n const page=v.getPageView(p-1),vp=page.pdfPage.getViewport({scale:1});\n const [x,y]=vp.convertToPdfPoint(0,top);\n v.scrollPageIntoView({pageNumber:p,destArray:[null,{name:\'XYZ\'},x,y,null],ignoreDestinationZoom:true});\n };\n if(app.pdfViewer.pagesCount&&app.pdfViewer.getPageView(p-1)?.pdfPage)move();\n app.eventBus.on(\'pagesloaded\',()=>requestAnimationFrame(move),{once:true})\n }catch(e){console.warn(e)}\n };\n $(\'paper\').replaceChildren(frame)\n }\n $(\'jump\').onchange=e=>show(+e.target.value);$(\'prev\').onclick=()=>show(pos-1);$(\'next\').onclick=()=>show(pos+1);\n $(\'closepdf\').onclick=()=>{chosen=null;$(\'q2\').value=\'\';render();$(\'q2\').focus()};\n show(0);area.scrollIntoView({block:\'start\',behavior:\'smooth\'})\n}\nfunction originalNames(o){return ({4:split(\'隔離措施建議|標準防護措施|注射藥劑準備與施打作業常見錯誤樣態|安全注射執行情形查檢表|安全注射查檢表稽核方式參考|接觸傳染防護措施|飛沫傳染防護措施|空氣傳染防護措施|附錄 A · 依感染原及感染情形建議之防護措施及執行期間\',\'Isolation guidance|Standard precautions|Injection preparation and administration errors|Safe injection checklist|Audit instructions|Contact precautions|Droplet precautions|Airborne precautions|Appendix A · Precautions and duration\'),5:split(\'指引|查檢表\',\'Guide|Checklist\'),9:split(\'建議|組合式照護\',\'Guide|Bundles\'),14:split(\'醫院|門急診|救護運送\',\'Hospital|Clinic & ED|EMS\'),16:split(\'醫院|門急診|救護運送\',\'Hospital|Clinic & ED|EMS\'),19:split(\'指引|查檢表\',\'Guide|Checklist\'),22:split(\'穿戴|脫除\',\'Donning|Doffing\')})[o.i]||[T(\'指引全文\',\'Full guide\')]}\nfunction namesFor(o){\n const base=originalNames(o);\n return o.f.map((url,j)=>o.i===4&&base[o.slots?.[j]??j]?base[o.slots?.[j]??j]:o.attachments?.[url]||((o.f.length===1)?o.t:base[j]||T(\'附件 \',\'Attachment \')+(j+1)))\n}\nfunction libraryRows(o){\n const names=namesFor(o),groups={0:T(\'總覽\',\'Overview\'),1:T(\'標準防護與安全注射\',\'Standard precautions & injection safety\'),5:T(\'傳染途徑別防護\',\'Transmission precautions\'),8:T(\'附錄\',\'Appendix\')};\n return o.f.map((u,j)=>(o.i===4&&groups[o.slots?.[j]??j]?\'<h3>\'+groups[o.slots?.[j]??j]+\'</h3>\':\'\')+\'<div class="file"><button onclick="pick(\'+o.i+\',\'+j+\')">\'+esc(names[j])+\' ↗</button>\'+link(direct[u]||u,\'PDF\')+(o.words?.[o.slots?.[j]??j]?link(o.words[o.slots?.[j]??j],\'Word\'):\'\')+\'</div>\').join(\'\')+Object.entries(o.attachments||{}).filter(([u])=>!o.f.includes(u)&&!Object.values(o.words||{}).includes(u)).map(([u,name])=>\'<div class="file">\'+link(u,esc(name)+\' ↗\')+\'</div>\').join(\'\')\n}\nlet chosen=null,filtered=[];\nfunction pick(i,j,n=0,y=0,key=\'\'){\n let o=data[i],u=o.f[j];chosen={o,j,n,y,key,u,doc:corpus[u]};cat=0;only=false;\n $(\'q\').value=en?o.e:o.t;$(\'q2\').value=key||namesFor(o)[j];render()\n}\nfunction chapterList(rows,b){\n filtered=[];let tags=[],query=norm(b);\n for(let o of rows){let titles=namesFor(o);\n o.f.forEach((u,j)=>{\n let headers=corpus[u]?.heads||[],buttons=[];\n for(let [key,n,y] of headers){\n if(query&&!norm(key).includes(query)&&!norm(titles[j]).includes(query)&&!chosen)continue;\n let k=filtered.push([o.i,j,n,y,key])-1;\n buttons.push(\'<button onclick="pick(...filtered[\'+k+\'])">\'+\'<span class="entryTitle">\'+esc(key)+\'</span><small>p. \'+(n+1)+\'</small></button>\')\n }\n if(buttons.length||o.f.length>1&&!query||norm(titles[j]).includes(query)&&query){\n tags.push(\'<div class="chapter"><button class="chaptername" onclick="pick(\'+o.i+\',\'+j+\')">\'+esc((rows.length>1?(en?o.e:o.t)+\' · \':\'\')+(o.f.length>1?titles[j]:T(\'章節目錄\',\'Sections\')))+\' ↗</button><div class="toc">\'+buttons.join(\'\')+\'</div></div>\')\n }\n })}return tags.join(\'\')\n}\nfunction second(rows){\n let id=++ver;clearTimeout(timer);let a=$(\'q\').value.trim(),b=$(\'q2\').value.trim();\n $(\'q2\').disabled=!a;$(\'reader\').hidden=true;$(\'reader\').replaceChildren();\n $(\'choices\').innerHTML=a&&rows.length<=5?chapterList(rows,b):\'\';\n if(!a||!b)return;\n timer=setTimeout(()=>lookup(rows,b,id),450)\n}\nfunction render(){\n let cats=categories();$(\'cats\').innerHTML=\'<b>\'+T(\'主題分類\',\'Topics\')+\'</b>\'+cats.map((v,i)=>btn(\'<span>\'+(i?\'0\'+i+\'\u3000\':\'\')+v+\'</span><strong>\'+data.filter(o=>!i||o.c==i).length+\'</strong>\',\'chooseCat(\'+i+\')\',cat==i)).join(\'\');\n $(\'fav\').textContent=\'★ \'+T(\'收藏\',\'Saved\')+\' \'+stars.length;$(\'fav\').className=only?\'on\':\'\';\n let raw=$(\'q\').value.trim(),keys=raw.toLowerCase().split(/\\s+/),exact=data.find(x=>x.t===raw||x.e===raw),rows=data.filter(o=>(!cat||o.c==cat)&&(!only||stars.includes(o.i))&&(exact?o===exact:keys.every(k=>[o.t,o.e,o.k,o.z,o.a,cats[o.c],...namesFor(o)].join(\' \').toLowerCase().includes(k))));\n rows.sort((a,b)=>order==1?a.c-b.c:order==2?(en?a.e.localeCompare(b.e):a.t.localeCompare(b.t,\'zh-Hant\')):b.d.localeCompare(a.d));\n $(\'count\').textContent=T(\'指引清單\u3000\',\'Guidelines\u3000\')+rows.length+\' / 33\';\n $(\'cards\').innerHTML=rows.map(o=>{\n let {i,t,d,u,f,c}=o,saved=stars.includes(i);\n return \'<article class="\'+(i===4?\'isolation\':\'\')+\'"><div class="row"><span class="chip">\'+cats[c]+\'</span><button class="star" aria-label="\'+T(\'收藏\',\'Bookmark\')+\'" aria-pressed="\'+saved+\'" onclick="star(\'+i+\')">\'+(saved?\'★\':\'☆\')+\'</button></div><h2>\'+T(t,o.e)+\'</h2>\'+(en?\'<div class="muted">\'+t+\'</div>\':\'\')+\'<small>\'+T(\'官網更新 \',\'Source date \')+d+(o.partial.length?T(\' · 文字不全 \',\' · Partial \')+o.partial.join(\' / \'):\'\')+(o.bad?T(\' · 同步異常，請核對原檔\',\' · Check original\'):\'\')+(o.review?T(\' · 版本待核對\',\' · Verify version\'):\'\')+\'</small>\'+libraryRows(o)+\'<div class="actions">\'+btn(T(\'查閱章節\',\'Sections\'),\'selectGuide(\'+i+\')\',true)+link(f.includes(u)?home:u,T(\'官網 ↗\',\'CDC ↗\'))+\'</div></article>\'\n }).join(\'\')||\'<article>\'+T(\'查無指引，請調整關鍵字或清除篩選。\',\'No results. Reset filters.\')+\'</article>\';second(rows)\n}\nfunction selectGuide(i){chosen=null;findIt(en?data[i].e:data[i].t);$(\'q2\').focus();$(\'one\').scrollIntoView({block:\'start\'})}\nfunction chooseCat(i){chosen=null;cat=i;$(\'q\').value=$(\'q2\').value=\'\';render()}\n\nfunction setType(value){\n const sizes=[16,19,22];\n const level=[0,1,2].includes(Number(value))?Number(value):0;\n document.documentElement.style.fontSize=sizes[level]+\'px\';\n $(\'fontSize\').value=String(level);save(\'typeScale\',level)\n}\nfunction init(){\n $(\'fontname\').textContent=T(\'字級\',\'Text size\');\n $(\'fontSize\').innerHTML=opts(split(\'標準|大|特大\',\'Standard|Large|Extra large\'));\n setType(read(\'typeScale\',0));$(\'fontSize\').onchange=e=>setType(e.target.value);\n $(\'backTop\').textContent=T(\'↑ 回到頂端\',\'↑ Back to top\');\n $(\'backTop\').onclick=()=>{window.scrollTo({top:0,behavior:matchMedia(\'(prefers-reduced-motion: reduce)\').matches?\'instant\':\'smooth\'});$(\'title\').focus({preventScroll:true})};\n$(\'one\').textContent=T(\'01\u3000疾病或指引\',\'01\u3000Disease or guide\');$(\'two\').textContent=T(\'02\u3000章節或內文關鍵字（選填）\',\'02\u3000Text search (optional)\');$(\'q2\').placeholder=T(\'例如 病人分流、訪客管理\',\'e.g. triage, visitors\');$(\'names\').innerHTML=data.map(o=>\'<option value="\'+T(o.t,o.e)+\'">\').join(\'\');document.documentElement.lang=en?\'en\':\'zh-Hant\';\n$(\'theme\').innerHTML=opts(split(\'山湖晨霧|海岸夕照|杉林深谷|雪峰晴空|星夜群山|沙丘落日|海島晴灣|紫暮丘陵\',\'Misty lake|Sunset coast|Pine valley|Snow peaks|Starry night|Desert dunes|Island bay|Violet hills\'));$(\'theme\').value=palette;$(\'theme\').ariaLabel=T(\'佈景\',\'Theme\');$(\'glass\').textContent=T(\'背景透明度\',\'Background transparency\');$(\'lang\').textContent=T(\'English\',\'繁體中文\');\n$(\'kicker\').textContent=T(\'臨床查詢  /  5 大主題  ·  33 項資源\',\'CLINICAL INDEX  /  5 TOPICS  ·  33 RESOURCES\');\n$(\'title\').textContent=T(\'醫療機構感染管制指引索引\',\'Infection control guide finder\');\n$(\'desc\').textContent=T(\'只填第一格可開啟 PDF。加填第二格會開啟完整 PDF 並定位到相符章節或關鍵字。可從下方目錄選取章節。\',\'Use field 1 for PDF links. Add field 2 for the full PDF at the matching section. Choose a section below.\');\n$(\'q\').ariaLabel=$(\'q\').placeholder=T(\'搜尋疾病、處置或場域，例如  針扎、洗腎、PPE、立百…\',\'Search conditions, procedures or settings, e.g. sharps, dialysis, PPE…\');\n$(\'sort\').innerHTML=opts(split(\'依官網更新日|依主分類|依名稱\',\'Latest CDC update|By topic|By title\'));$(\'sort\').value=order;$(\'sort\').ariaLabel=T(\'排序\',\'Sort\');$(\'reset\').textContent=T(\'清除篩選\',\'Reset\');\n$(\'foot\').innerHTML=link(home,T(\'疾管署指引清單 ↗\',\'Taiwan CDC ↗\'))+\'<p>\'+T(\'非官方索引。章節名稱取自 PDF 文字層，請核對原文與最新版本。\',\'Unofficial index. Verify sections and dates against the original files.\')+\'</p><details><summary>\'+T(\'同步狀態與紀錄\',\'Sync status and history\')+\'</summary><p>SYNC_STATUS</p>\'+link(\'history.json\',T(\'更新紀錄\',\'History\'))+link(\'chapters.json\',T(\'章節核對表\',\'Chapters\'))+\'</details>\';\n const details=$(\'foot\').querySelector(\'details\');\n for(const o of data.filter(o=>o.reason||o.partial.length)){\n   const item=document.createElement(\'p\'),parts=o.partial.map(t=>t.replace(/^#(\\d+)/,(_,n)=>namesFor(o)[Number(n)-1]||n));\n   item.textContent=[o.t,...parts,o.reason].filter(Boolean).join(\' ｜ \');details.appendChild(item)\n }\n theme();render()}\nfunction findIt(v){chosen=null;cat=mode=0;only=false;$(\'q\').value=v;$(\'q2\').value=\'\';render()}\nfunction star(i){stars=stars.includes(i)?stars.filter(x=>x!==i):stars.concat(i);save(\'stars\',stars);render()}\n$(\'alpha\').value=read(\'bgtrans\',\'32\');$(\'alpha\').oninput=theme;$(\'theme\').onchange=e=>{palette=+e.target.value;theme()};$(\'sort\').onchange=e=>{order=+e.target.value;render()};$(\'lang\').onclick=()=>{en=!en;save(\'en\',en);init()};$(\'q\').oninput=()=>{chosen=null;$(\'q2\').value=\'\';if(!$(\'q\').value.trim())$(\'q2\').value=\'\';render()};$(\'q2\').oninput=()=>{chosen=null;render()};$(\'reset\').onclick=()=>findIt(\'\');$(\'fav\').onclick=()=>{only=!only;render()};init()\n</script></body></html>'
if __name__=='__main__': main(TEMPLATE)
