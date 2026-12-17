"""Paper20 | Python 3.10+ | no keys, no signed transactions, no exchange orders.
Run python Paper20.py --help. Use --discover for live screening or --signals for verified scanner alerts.
One writer per ledger. Do not run a second simulation on the same ledger.
Example input via --signals new.json (array of records, Unix seconds UTC):
[{"chain":"solana","token":"MINT","pool":"POOL","symbol":"NAME","at":1797470760,
"liquidity":150000,"signals":["buyers","volume"],"sources":["https://example.org/a","https://example.com/b"]}]
Use GeckoTerminal network, base token and pool. Upstream must verify independent
sources, risk checks and timestamps. --loop polls prices for supplied signals
every minute, rereading the input each cycle. Live discovery requires RELAY_API_KEY in the environment.
"""
import fcntl
from discovery import DEMO_INTERVAL, address, demo_cooldown, discover
import argparse, datetime as dt, json, math, os, re, time, urllib.request
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

ROOT='https://api.geckoterminal.com/api/v2/networks/'
CHAINS={'ethereum':'eth','eth':'eth','solana':'solana','bnb':'bsc','bsc':'bsc','base':'base'}
FEE,SLIP,GAS=.0095,.01,.10
START='<!-- paper20-v1 -->'
def stamp(t):
    return dt.datetime.fromtimestamp(t,ZoneInfo('Europe/London')).strftime('%Y-%m-%d %H:%M:%S %Z')
def key(c,a):
    return a if c=='solana' else a.lower()
def get(url):
    with urllib.request.urlopen(url,timeout=15) as r:
        return json.load(r)
def accept(book,s,now):
    c=CHAINS[s['chain'].lower()]
    token=key(c,s['token'])
    if len(book)>=20 or any(t['chain']==c and t['token']==token for t in book): return
    pool=key(c,s['pool'])
    address(c,token)
    address(c,pool,pool=True)
    domains={urlparse(u).hostname for u in s['sources'] if u.startswith('https://') and urlparse(u).hostname}
    if len(domains)<2 or not s['liquidity']>=100000 or len(set(s['signals'])&{'buyers','volume','catalyst'})<2:
        raise ValueError('Insufficient evidence')
    if not 0<=now-s['at']<=600: raise ValueError('Stale or future signal')
    book.append(dict(chain=c,token=token,pool=pool,symbol=re.sub('[^a-zA-Z0-9_-]','',s['symbol'])[:30],
        at=s['at'],signals=s['signals'],sources=s['sources'],liquidity=s['liquidity'],
        evidence=s.get('evidence',{}),cursor=s['at'],fills=[],left=0,closed=False))
def process(t,when,p):
    if t['closed'] or when<=t['cursor'] or not math.isfinite(p) or p<=0: return
    t['cursor']=when
    t['last']=p
    if not t['fills']:
        t['entry']=p
        t['left']=qty=(50-GAS)*(1-FEE-SLIP)/p
        cash=-50
        cost=50-qty*p
        reason='open'
    else:
        qty=t['left']
        change=p/t['entry']-1
        if change<=-.10+1e-10: reason='stop'
        elif change>=.35-1e-10: reason='target'
        elif when-t['fills'][0][0]>=86400: reason='timeout'
        elif change>=.20-1e-10 and len(t['fills'])==1: qty/=2; reason='half'
        else: return
        t['left']-=qty
        t['closed']=t['left']==0
        cash=max(0,qty*p*(1-FEE-SLIP)-GAS)
        cost=qty*p-cash
    t['fills'].append([when,reason,p,qty,cost,cash])
def candles(t,now):
    # Read forward in bounded windows so restarts can recover arbitrarily old positions.
    start=max(t['cursor']//60*60,t.get('scanned_until',0))
    end=min(now//60*60,start+120*60)
    if end<=start: return []
    url=(ROOT+t['chain']+'/pools/'+t['pool']+'/ohlcv/minute'
         +'?limit=120&currency=usd&token=base&before_timestamp='+str(end))
    data=get(url)
    if key(t['chain'],data['meta']['base']['address'])!=t['token']:
        raise ValueError('Mint mismatch')
    rows={}
    for ts,op,hi,lo,close,v in data['data']['attributes']['ohlcv_list']:
        if start<=ts and t['at']<=ts and t['cursor']<ts+60<=end and float(v)>0:
            price=float(close)
            if not math.isfinite(price) or price<=0: raise ValueError('Invalid close')
            rows[ts+60]=price
    # Revisit recent empty minutes while the provider indexes trades.
    t['scanned_until']=max(start,min(end,now//60*60-300))
    return sorted(rows.items())
def writeoff(t,now,evidence):
    """Only for documented unsellable holdings, never API downtime."""
    if t['closed'] or not t['left'] or not evidence.startswith('https://'): raise ValueError('Invalid writeoff')
    t['fills'].append([now,'verified unsellable',0,t['left'],0,0])
    t.update(left=0,closed=True,warning='',cursor=now)
    t['sources'].append(evidence)
def tick(t,now):
    if t['closed']: return
    try:
        bars=candles(t,now)
        for ts,p in bars:
            if ts-t['cursor']>180: t['gap']=True
            process(t,ts,p)
            if t['closed']: break
        t['warning']='Waiting for fresh price' if not t['closed'] and now-t['cursor']>180 else ''
    except Exception as e: t['warning']='Price feed unavailable ('+type(e).__name__+')'
def read(path):
    if not path.exists(): raise FileNotFoundError('Supply the existing ledger or initialise with --init')
    b=path.read_text().split(START)
    if len(b)!=2: raise ValueError('Unexpected ledger. Do not reset.')
    return json.loads(b[1].split('```json\n')[1].split('\n```')[0])
def net(t): return sum(f[5] for f in t['fills'])
def save(path,book):
    done=[t for t in book if t['closed']]
    realized=sum(map(net,done))
    fees=sum(f[4] for t in book for f in t['fills'])
    cash=1000+sum(map(net,book))
    liquidation=sum(max(0,t['left']*t['last']*(1-FEE-SLIP)-GAS)
                    for t in book if t['left']>0)
    equity=cash+liquidation
    out=['# Paper20 · Meme coin test','',f'**{len(book)}/20 signals · {len(done)} closed · USD {cash:,.2f} cash**','',
         f'Estimated liquidation equity ${equity:,.2f} · Total fee-adjusted P&L ${equity-1000:+.2f} (last observed closes)', '',
         f'Closed P&L ${realized:+.2f} · Estimated costs (all trades) ${fees:.2f} · Wins {sum(net(t)>0 for t in done)}',
         '', 'London time · Simulation only · Cash excludes the value of open tokens.','',
         '| # | Symbol | Network | Status | Costs | Closed P&L |','|---|---|---|---|---:|---:|']
    details=[]
    for i,t in enumerate(book,1):
        status='Closed' if t['closed'] else ('Open' if t['fills'] else 'Pending')
        pnl=f'${net(t):+.2f}' if t['closed'] else '—'
        out.append(f"| {i} | {t['symbol']} | {t['chain']} | {status} | ${sum(f[4] for f in t['fills']):.2f} | {pnl} |")
        details.extend(['',f"### {i} · {t['symbol']} · {stamp(t['at'])}",'',f"Token `{t['token']}` · Pool `{t['pool']}`",'',
         f"Signals {', '.join(t['signals'])} · Liquidity ${t['liquidity']:,.0f} · Remaining units {t['left']:.9g}",'',
         ' '.join(t['sources']),''])
        for at,why,p,q,c,v in t['fills']:
            details.append(f'- {stamp(at)} · {why} · {q:.9g} units at ${p:.9g} · costs ${c:.3f} · cash ${v:+.2f}')
        if t.get('warning'): details.append('Price check pending — '+t['warning'])
        if t.get('gap'): details.append('Data gap over three minutes. Intraperiod moves may have been missed.')
    out.extend(['','## Simulation rules','',
      'First 20 distinct verified token alerts from the scanner, $50 each including costs. Start with the first complete traded USD minute after the alert. Check subsequent GeckoTerminal closes in order. Sell half at +20%, all remaining at +35% or −10%, otherwise exit after 24 hours. A jump through both targets closes all. Use observed closes, never assumed trigger prices. Missing prices stay pending.','',
      'Each simulated fill models 0.95% platform fee plus 1% slippage and $0.10 network cost. No separate pool fees, token taxes, failed transactions or MEV modelled. Results can overstate live returns.','',*details,'','## Recovery data','',START,'```json',json.dumps(book,ensure_ascii=True,allow_nan=False,indent=1),'```',''])
    tmp=path.with_suffix('.tmp')
    tmp.write_text('\n'.join(out))
    os.replace(tmp,path)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--ledger',type=Path,default=Path('Meme-Paper-20.md'))
    inputs=p.add_mutually_exclusive_group()
    inputs.add_argument('--signals',type=Path)
    inputs.add_argument('--discover',action='store_true')
    p.add_argument('--init',action='store_true')
    p.add_argument('--writeoff',nargs=2,metavar=('ID','PUBLIC_EVIDENCE_URL'))
    p.add_argument('--loop',action='store_true')
    a=p.parse_args()
    if a.discover and not os.environ.get('RELAY_API_KEY'):
        p.error('Set RELAY_API_KEY in the environment')
    with a.ledger.with_suffix(a.ledger.suffix+'.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            p.error('Ledger already in use')
        if a.discover and a.loop:
            from threading import Thread
            from paper20_research import supervise
            Thread(target=supervise, args=(a.ledger,), daemon=True, name='paper20-research').start()
        run_worker(a)

def run_worker(a):
    if a.init and not a.ledger.exists(): save(a.ledger,[])
    def record(event):
        with a.ledger.with_suffix('.audit.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(event, allow_nan=False) + '\n')

    def log(message):
        print(message, flush=True)
        if a.discover:
            record(dict(timestamp=int(time.time()), event="worker", message=message))

    demo = a.discover and bool(os.environ.get('COINGECKO_DEMO_API_KEY'))
    schedule_path = a.ledger.with_suffix('.demo-schedule.json')
    def checkpoint(deadline, failures):
        tmp = schedule_path.with_suffix('.tmp')
        tmp.write_text(json.dumps(dict(next_request=deadline, failures=failures)))
        os.replace(tmp, schedule_path)

    schedule = json.loads(schedule_path.read_text()) if demo and schedule_path.exists() else {}
    failures = schedule.get('failures',0)
    next_request = time.monotonic() + max(0,schedule.get('next_request',0)-time.time())
    buyer_samples={}
    while True:
        book=read(a.ledger)
        now=int(time.time())
        if a.discover and len(book)<20 and (not demo or time.monotonic() >= next_request):
            if demo:
                next_request = time.monotonic() + DEMO_INTERVAL
                checkpoint(time.time() + DEMO_INTERVAL, failures)
            try:
                for signal in discover(book,buyer_samples,record):
                    accept(book,signal,max(signal['at'],int(time.time())))
                    save(a.ledger,book)
                if demo and failures:
                    failures = 0
                    checkpoint(time.time() + max(0,next_request-time.monotonic()), failures)
            except (ValueError,KeyError,TypeError,OSError) as exc:
                if demo and getattr(exc,'code',None) == 429:
                    failures += 1
                    delay = demo_cooldown(failures, exc.headers.get('Retry-After') if exc.headers else None, time.time())
                    next_request = time.monotonic() + delay
                    checkpoint(time.time() + delay, failures)
                    log(f"CoinGecko Demo rate limited; discovery paused for {math.ceil(delay)} seconds")
                log(f"Discovery unavailable: {type(exc).__name__} {getattr(exc,'code','')}")
        if a.signals and a.signals.exists():
            for s in sorted(json.loads(a.signals.read_text()),key=lambda s:s['at']):
                if 0<=now-s['at']<=600:
                    accept(book,s,now)
        if a.writeoff:
            number,proof=a.writeoff
            if int(number)<1: raise ValueError('Invalid ID')
            writeoff(book[int(number)-1],now,proof)
            a.writeoff=None
        for t in book:
            tick(t,now)
            if t.get('warning'): log(f"{t['symbol']} {t['warning']}")
        save(a.ledger,book)
        log(f"{stamp(now)} {len(book)} signals {sum(t['closed'] for t in book)} closed")
        if not a.loop or (not a.discover and sum(t['closed'] for t in book)==20): break
        pause = max(5,60-(time.time()-now))
        if demo and len(book)<20:
            pause = min(pause,max(0,next_request-time.monotonic()))
        time.sleep(pause)
if __name__=='__main__': main()
