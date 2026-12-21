import unittest

from catalog_fixtures import product
from inventory_hub.services.inventory_matching.existing import matches


class ExistingModelTests(unittest.TestCase):
    def test_total_leaf_options_do_not_create_a_family_or_override_explicit_axes(self):
        from inventory_hub.services.inventory_matching.plan import compatible
        from inventory_hub.services.product_links import offer_attributes
        size = dict(name='Veľkosť', value='L')
        offer = product(parameters=[size, dict(name='Materiál', value='Cotton')])
        self.assertEqual(offer_attributes(offer), [])
        offer.supplier, offer.name = 'total-outdoor', 'Example'
        card = dict(sku=offer.code, name='Example', brand=offer.brand, attributes=[])
        self.assertEqual(offer_attributes(offer), [size])
        self.assertFalse(matches(card, offer))
        self.assertFalse(compatible('Example', offer.brand, offer.code, offer))
        self.assertFalse(matches(dict(card, attributes=[dict(name='Size', value='XL')]), offer))
        self.assertTrue(matches(dict(card, attributes=[size]), offer))
        self.assertFalse(offer.variant_attributes)
        self.assertIsNone(offer.group_code)
        self.assertEqual(offer.variant_relationship, 'not_provided')
        offer.variant_attributes = product(variant_attributes=[dict(name='Size', value='M')]).variant_attributes
        self.assertFalse(matches(dict(card, attributes=[size]), offer))
        self.assertFalse(compatible('Example', offer.brand, offer.code, offer, [size]))
        volume = dict(name='Objem', value='2 l')
        bag = product(parameters=[volume, dict(name='Farba', value='modrá')])
        bag.supplier, bag.name = 'total-outdoor', 'Example'
        self.assertFalse(matches(dict(card, attributes=[volume]), bag))
        self.assertTrue(matches(dict(card, attributes=[volume, dict(name='Color', value='Blue')]), bag))

    def test_northfinder_generation_is_never_dropped(self):
        offer = product(variant_relationship='explicit',
                        variant_attributes=[dict(name='Veľkosť', value='S'), dict(name='Farba', value='black')])
        offer.supplier, offer.brand, offer.code = 'northfinder', 'Northfinder', '110000-123-012'
        offer.name = offer.group_name = 'Dámske nohavice ALPHA4'
        card = dict(name='Northfinder | Alpha IV S Black', sku='ZZ-123AB-123S', brand='Northfinder', attributes=[])
        self.assertTrue(matches(card, offer))
        self.assertTrue(matches(dict(card, name='Alpha 4 S Black'), offer))
        for name in ['Alpha III S Black', 'Alpha S Black', 'Alpha IV S Blue', 'Alpha 4 XL Black', 'Alpha IV Pro S Black']:
            self.assertFalse(matches(dict(card, name=name), offer))

    def test_spokey_exact_model_and_reference(self):
        offer = product()
        offer.name = 'Spokey TEST PLUS 200 Turistický stan, zelený'
        offer.code, offer.supplier, offer.brand = 'K012345', 'spokey', 'Spokey'
        card = dict(sku=offer.code, name='Spokey | Test Plus 200 – K012345', brand=offer.brand, attributes=[])
        self.assertTrue(matches(card, offer))
        for name in ['Test', 'Test Plus', 'Test Plus 20', 'Test Plus 200 – K012346']:
            self.assertFalse(matches(dict(card, name=name), offer))
        self.assertFalse(matches(dict(card, sku='K000000', name='Test Plus 200'), offer))
        self.assertFalse(matches(dict(card, attributes=[dict(name='Size', value='L')]), offer))
        offer.group_code = 'TEST'
        self.assertFalse(matches(card, offer))

    def test_vertone_requires_the_whole_model_and_inline_axes(self):
        offer = product()
        offer.name = 'Prilba Petzl Sample Pro farba Červená veľkosť S/M'
        offer.code, offer.supplier, offer.brand = 'P000', 'vertone', 'Petzl'
        attrs = [dict(name='Color', value='Red'), dict(name='Size', value='S/M')]
        card = dict(sku=offer.code, name='Petzl | Sample Pro – P000', brand=offer.brand, attributes=attrs)
        self.assertTrue(matches(card, offer))
        self.assertFalse(matches(dict(card, attributes=attrs[:1]), offer))
        self.assertFalse(matches(dict(card, name='Petzl | Sample'), offer))
        offer.name += ' farba Modrá'
        self.assertFalse(matches(card, offer))

    def test_confirmed_master_variant_requires_matching_order_code(self):
        from inventory_hub.adapters import ticket_to_the_moon_catalog as moon
        offer = product(variant_attributes=[dict(name='Color', value='Black')])
        offer.supplier, offer.brand, offer.name = moon.SUPPLIER, moon.BRAND, 'Sample Black'
        offer.code = offer.manufacturer_code = 'TMSAMPLE03'
        offer.eans = ['4000000000006']
        offer.metadata = dict(master='2026', variant=offer.code, model='Sample', barcode=offer.eans[0])
        card = dict(name='TTTM Sample', sku='TM-TMSAMPLE03', brand=moon.BRAND, attributes=[])
        self.assertTrue(matches(card, offer))
        self.assertFalse(matches(dict(card, sku='TM-TMSAMPLE04'), offer))
        self.assertFalse(matches(dict(card, attributes=[dict(name='Color', value='Red')]), offer))
