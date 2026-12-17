"""Read-only Paper20 study. Run beside the worker with the same ledger path."""
import argparse
import datetime as dt
import fcntl
import json
import math
import os
import time
from pathlib import Path

from Paper20 import FEE, GAS, ROOT, SLIP, get, key, read


def prices(trade, payload):
    chain = trade['chain']
    if key(chain, payload['meta']['base']['address']) != trade['token']:
        raise ValueError('Pool mint mismatch')
    bars = sorted((ts + 60, close) for ts, _, _, _, close, volume
                  in payload['data']['attributes']['ohlcv_list']
                  if volume > 0 and math.isfinite(close) and close > 0)
    entry, _, price, quantity, _, _ = trade['fills'][0]
    marks = {}
    for minutes in (-60, -15, 30, 60):
        cutoff = entry + minutes * 60
        past = [(ts, close) for ts, close in bars if cutoff - 180 <= ts <= cutoff]
        mark = {'cutoff': cutoff}
        marks[str(minutes)] = mark
        sales = [f for f in trade['fills'][1:] if f[0] <= cutoff]
        remaining = max(0, quantity - sum(f[3] for f in sales))
        if past:
            ts, close = past[-1]
            mark.update(close_at=ts, usd=close)
            if minutes < 0:
                mark['run_pct'] = 100 * (price / close - 1)
        if minutes > 0 and (not remaining or past):
            proceeds = sum(f[5] for f in sales)
            if remaining:
                proceeds += max(0, remaining * close * (1 - FEE - SLIP) - GAS)
            mark['net_usd'] = proceeds + trade['fills'][0][5]
    return marks


def buyers(trade, payload, observed):
    start = trade['fills'][0][0]
    end = start + 360
    swaps = [(dt.datetime.fromisoformat(row['attributes']['block_timestamp'].replace('Z', '+00:00')).timestamp(),
              row['attributes']) for row in payload['data']]
    result = {'start_exclusive': start, 'end_inclusive': end, 'queried_at': observed}
    if not swaps or min(ts for ts, _ in swaps) > start:
        return dict(result, status='history unavailable')
    if max(ts for ts, _ in swaps) < end:
        return dict(result, status='awaiting indexed coverage')
    buys = [s for ts, s in swaps if start < ts <= end and s['kind'] == 'buy'
            and key(trade['chain'], s['to_token_address']) == trade['token']]
    if any(not s.get('tx_from_address') for s in buys):
        return dict(result, status='buyer identity missing')
    return dict(result, status='covered', buy_swaps=len(buys),
                distinct_buyers=len({s['tx_from_address'] for s in buys}))


def observe(book, records, now):
    for trade in book[:20]:
        if not trade['fills']:
            continue
        fill = trade['fills'][0]
        record = records.setdefault(trade['chain'] + ':' + trade['token'], {})
        record.update(symbol=trade['symbol'], pool=trade['pool'], entry=fill,
                      previous_buyers=trade['evidence'].get('previous_buyers'),
                      signal_buyers=trade['evidence'].get('buyers'))
        pool = ROOT + trade['chain'] + '/pools/' + trade['pool']
        if now >= fill[0] + 370 and 'buyer_window' not in record:
            window = buyers(trade, get(pool + '/trades'), now)
            if window['status'] != 'awaiting indexed coverage' or now > fill[0] + 1800:
                record['buyer_window'] = window
        if now >= fill[0] + 3720 and (trade['closed'] or trade['cursor'] >= fill[0] + 3600):
            if 'marks' not in record:
                url = pool + '/ohlcv/minute?limit=180&currency=usd&token=base&before_timestamp=' + str(fill[0] + 3600)
                record['marks'] = prices(trade, get(url))


def collect(ledger):
    out = ledger.with_suffix('.research.json')
    with out.with_suffix('.research.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        records = json.loads(out.read_text()) if out.exists() else {}
        print(f'Research observer active: {len(records)} saved records', flush=True)
        while True:
            now = int(time.time())
            delay = 15
            try:
                book = read(ledger)
                for trade in book[:20]:
                    try:
                        observe([trade], records, now)
                    except Exception as exc:
                        print('Research fetch:', type(exc).__name__, getattr(exc, 'code', ''), flush=True)
                        if getattr(exc, 'code', None) == 429:
                            retry_after = exc.headers.get('Retry-After', '')
                            delay = max(60, int(retry_after) if retry_after.isdigit() else 120)
                            break
            except (OSError, ValueError) as exc:
                print('Research ledger:', type(exc).__name__, flush=True)
            finally:
                tmp = out.with_suffix('.json.tmp')
                tmp.write_text(json.dumps(records, indent=2, allow_nan=False))
                os.replace(tmp, out)
            if len(records) == 20 and all('buyer_window' in r and 'marks' in r for r in records.values()):
                return
            time.sleep(delay)


def supervise(ledger):
    while True:
        try:
            collect(ledger)
            return
        except BlockingIOError:
            # A previous observer owns this study during a rolling handover.
            pass
        except Exception as exc:
            print('Research observer restart:', type(exc).__name__, flush=True)
        time.sleep(15)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('ledger', type=Path)
    collect(parser.parse_args().ledger)
