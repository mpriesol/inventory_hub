import unittest
from decimal import Decimal as D
from types import SimpleNamespace as Record

from test_fifo_cost_projection import layer, product_evidence
from inventory_hub.services import stock_card_prices as prices
from inventory_hub.services.invoice_products import presentation


class CardTests(unittest.TestCase):
    def test_fifo_average_margin_markup_currency_and_quarantine(self):
        layers = [layer(1,'80'),layer(2,'95','2'),layer(3,'200','2',stock_status='quarantine')]
        p,w,b,state,_,roots=product_evidence(layers)
        b.qty_available=D(3)
        rows=[(p,w,b,state,l,roots[l.id],True) for l in layers]
        costs=prices.cost_view(rows)
        self.assertEqual(costs,{'next_cost':D(80),'average_cost':D(90)})
        def offer(currency,factor=1):
            return prices.offer('M',True,D(factor),prices.pricing('123','150',None,'23',currency),costs['next_cost'])
        self.assertEqual((offer('EUR')['margin'],offer('EUR')['markup']),(20,25))
        self.assertEqual(offer('EUR',2)['margin'],-60)
        self.assertIsNone(offer('CZK')['markup'])
        b.qty_available=D(0)
        self.assertIsNone(prices.cost_view(rows)['next_cost'])

    def test_native_final_price_public_pricelist_and_older_gross(self):
        group={'language':'sk','currency':'EUR','vat':'23','price_common':'200','pricelists':[
            {'name':'Trade','price_with_vat':90},{'name':'Retail','price_original':'150','price_with_vat':'123'}]}
        options={'prices_with_vat':False,'pricelists':[{'name':'Retail','default':True}]}
        observation=prices.upgates_price([group],options)
        self.assertEqual((observation['gross'],observation['net'],observation['original']),(123,100,246))
        self.assertIsNone(prices.upgates_price([group],{})['gross'])

    def test_invoice_variant_identity_padded_gtin_and_ambiguous_code(self):
        original=Record(ean=None,product_name='Original document label')
        feed=Record(name='Lamp', variant_attributes=[Record(value='Blue'),Record(value='XL')],eans=['04006381333931'])
        card=Record(name='Lamp long technical product title')
        item={'status':'matched','display_ean':'4006381333931'}
        view=presentation(original,card,feed,item)
        self.assertEqual(view,{'display_ean':'04006381333931','short_product_name':'Lamp Blue XL'})
        feed.eans.append('5901234123457')
        self.assertIsNone(presentation(original,card,feed,item)['display_ean'])
        self.assertEqual(presentation(original,card,feed,{**item,'status':'ambiguous'})['short_product_name'], original.product_name)
