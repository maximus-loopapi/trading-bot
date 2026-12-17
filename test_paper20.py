import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import discovery
import Paper20 as bot


class PaperRun(unittest.TestCase):
    def test_first_twenty_restart_partial_exit_and_equity(self):
        book = []
        for n in range(21):
            signal = dict(chain='eth', token=f'0x{n:040x}', pool='0x'+'1'*64,
                          symbol='TEST', at=60, liquidity=150000, signals=['buyers','volume'],
                          sources=['https://a.example/a','https://b.example/b'])
            bot.accept(book, signal, 60)
            bot.accept(book, signal, 60)
        self.assertEqual(len(book),20)
        for trade in book:
            bot.process(trade,120,1)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'ledger.md'
            bot.save(path,book)
            self.assertIn('USD 0.00 cash',path.read_text())
            book = bot.read(path)
            t = book[0]
            bot.process(t,180,1.20)
            bot.process(t,180,1.20)
            bot.process(t,240,1.35)
            self.assertEqual([f[1] for f in t['fills']],['open','half','target'])
            qty=(50-.10)*.9805
            self.assertAlmostEqual(bot.net(t),-50+qty/2*(1.20+1.35)*.9805-.20)
            self.assertTrue(t['closed'])
            bot.save(path,book)
            self.assertEqual(bot.read(path),book)

    def test_screen_and_model_gate(self):
        token='0x'+'a'*40
        pool='0x'+'b'*40
        attrs=dict(address=pool,transactions={'m5':{'buyers':20,'sellers':5}},
                   volume_usd={'m5':6000,'h1':20000},reserve_in_usd=150000)
        row=dict(attributes=attrs,relationships={'network':{'data':{'id':'base'}},
                 'base_token':{'data':{'id':'base_'+token}}})
        tokens={'base_'+token:dict(address=token,name='Sample',symbol='TEST')}
        dex=dict(pairs=[dict(chainId='base',pairAddress=pool,baseToken={'address':token},
                 liquidity={'usd':145000},volume={'m5':6400},txns={'m5':{'buys':23,'sells':8}})])
        flags='is_honeypot is_mintable cannot_sell_all is_blacklisted transfer_pausable is_proxy hidden_owner owner_change_balance slippage_modifiable personal_slippage_modifiable cannot_buy buy_tax sell_tax'
        report=dict.fromkeys(flags.split(),'0')
        report['is_open_source']='1'
        security={'code':1,'result':{token:report}}
        with patch.object(discovery,'fetch',side_effect=[dex,security]*2), patch.object(discovery,'relay_review',return_value='test') as review:
            self.assertIsNone(discovery.candidate(row,tokens,set(),{},300))
            self.assertIsNone(discovery.candidate(row,tokens,set(),{("base",pool):(0,20)},300))
            attrs['volume_usd']['h1']=90000
            self.assertIsNone(discovery.candidate(row,tokens,set(),{("base",pool):(0,12)},300))
            attrs['volume_usd']['h1']=20000
            self.assertEqual(discovery.candidate(row,tokens,set(),{("base",pool):(0,12)},300)['pool'],pool)
            report['is_honeypot']='1'
            self.assertIsNone(discovery.candidate(row,tokens,set(),{("base",pool):(0,12)},300))
            review.assert_called_once()

    def test_price_outage_then_recovery(self):
        trade=dict(chain='eth',token='abc',pool='xyz',at=61,cursor=61,fills=[],closed=False)
        with patch.object(bot,'get',side_effect=TimeoutError):
            bot.tick(trade,600)
        self.assertEqual(trade['fills'],[])
        bars=[[180,0,0,0,.89,1],[120,0,0,0,1,1],[60,0,0,0,3,1]]
        data={'meta':{'base':{'address':'abc'}},'data':{'attributes':{'ohlcv_list':bars}}}
        with patch.object(bot,'get',return_value=data):
            bot.tick(trade,600)
        self.assertEqual([(x[0],x[1]) for x in trade['fills']],[(180,'open'),(240,'stop')])
