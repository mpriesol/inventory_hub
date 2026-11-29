"""Synthetic source facts. No supplier originals or customer identifiers in Git."""
import unittest

from inventory_hub.adapters.northfinder_invoice_details import parse_document_details


def columns(left, right):
    return f'{left:<100}{right}'


class NorthfinderDocumentDetailsTests(unittest.TestCase):
    def test_separate_addresses_empty_optional_fields_and_signed_printed_balances(self):
        header = '\n'.join(columns(left, right) for left, right in (
            ('NORTHFINDER a.s.', 'Adresa dodania'),
            ('Ulica 1              IČO : 12345678', 'Odberateľ s.r.o.'),
            ('00000 Mesto          DIČ : 1000000001', 'Predajňa 1'),
            ('Slovensko            IČ DPH : SK1000000001', '00000 Mesto'),
            ('Spoločnosť je zapísaná v OR,Tel: +421 000', 'Slovensko'),
            ('vložka 999/X', ''),
            ('Symboly', ''),
            ('Konštantný  0008       Objednávka', 'Odberateľ s.r.o.'),
            ('Variabilný  001234     Sp. dopravy', 'Sídlo 5'),
            ('Špecifický             Sp. platby    Bankovým prevodom', '00000 Mesto'),
            ('Dátum dodania: 01.02.2025', 'Fakturačná adresa'),
            ('', 'Odberateľ s.r.o.'),
            ('', 'Sídlo 5'),
            ('', '00000 Mesto'),
            ('', 'IČO : 00000001    DIČ : 2000000001    IČ DPH : SK2000000001'),
        ))
        summary = '''Kód  Označenie dodávky
Celkom:       -1    -   12,30 EUR   -   12,30 EUR
Zaúčtovanie        Párovací symbol: TEST-1       Dátum účt. prípadu:  01.02.2025
Riadok   Popis       Dátum         Účet MD    Účet Dal   Čiastka
123      Oprava      01.02.2025    100000     200000     -  10,00
         balenia
Poznámka
Poznámka k oprave.
Sadzba DPH     Základ     Výška DPH   Celkom
nulová 0%        0,00       0,00        0,00    Zľava v %            0,00
základná 23%   - 10,00    - 2,30      - 12,30    Uhradené zálohou       0,00 EUR
CELKOM         - 10,00    - 2,30      - 12,30    Zostáva uhradiť    - 12,30 EUR'''
        details = parse_document_details([header + '\n' + summary])
        self.assertEqual(details['delivery_date'], '2025-02-01')
        self.assertNotIn('order_number', details)
        self.assertNotIn('delivery_method', details)
        self.assertNotIn('specific_symbol', details['payment'])
        self.assertEqual(details['payment'], dict(constant_symbol='0008', variable_symbol='001234',
                                                  method='Bankovým prevodom', amount_prepaid='0.00', amount_due='-12.30'))
        self.assertEqual(details['parties']['buyer']['company_id'], '00000001')
        self.assertEqual(details['parties']['supplier']['company_id'], '12345678')
        self.assertEqual(details['parties']['supplier']['registration_text'], 'Spoločnosť je zapísaná v OR, vložka 999/X')
        self.assertEqual(details['parties']['delivery']['address_lines'][0], 'Predajňa 1')
        self.assertEqual(details['parties']['buyer']['address_lines'][0], 'Sídlo 5')
        self.assertEqual(details['accounting']['symbol'], 'TEST-1')
        self.assertEqual(details['accounting']['entries'][0]['description'], 'Oprava balenia')
        self.assertEqual(details['accounting']['entries'][0]['amount'], '-10.00')
        self.assertEqual(details['vat_breakdown'][-1], dict(rate='23', net='-10.00', vat='-2.30', gross='-12.30'))
        self.assertEqual(details['table_summary'], dict(quantity='-1', printed_amounts=['-12.30', '-12.30']))
        self.assertEqual(details['notes'], 'Poznámka k oprave.')

    def test_bilingual_numbers_and_missing_balance_are_preserved(self):
        pages = ['\n'.join((
            'NORTHFINDER a.s.', 'IČO / Reg.No.: 12345678',
            'Variabilný symbol / Variable symbol       001234',
            'Objednávka / Order:   990; 991', 'Dátum dodania / Fulfilment:   01.02.2025',
            'Kód  Popis produktu',
        )), 'Znížená / Reduced 19%    10,00     1,90    11,90     Celková čiastka / Total amount  11,90 EUR']
        details = parse_document_details(pages)
        self.assertEqual(details['order_number'], '990; 991')
        self.assertEqual(details['payment'], {'variable_symbol': '001234'})
        self.assertEqual(details['vat_breakdown'], [dict(rate='19', net='10.00', vat='1.90', gross='11.90')])
