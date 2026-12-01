"""Coût des mélanges et des distributions (analyse) + frais d'achat.

Cas réel : note de l'éleveur, Salle B, mélange de 1 000 kg du 13/11/2026."""
from datetime import date
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from .models import User, Farm, Lot, FeedPurchase, FeedPreparation, Feed, Expense


class CostingTestCase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(email='o@ex.com', name='O', password='pw', role='PROPRIETAIRE')
        self.farm = Farm.objects.create(owner=self.owner, name='TELLA', capacity=5000)
        self.lot = Lot.objects.create(farm=self.farm, name='Salle B', breed='ISA', initial_quantity=1000,
                                      current_quantity=991, purchase_date=date(2026, 5, 24), purchase_price=19500000)
        self.api = APIClient(); self.api.force_authenticate(self.owner)
        d = date(2026, 11, 10)
        for name, kg, price in [('Maïs', 600, 1620000), ('Concentre', 150, 1650000), ('Poisson', 90, 900000),
                                ('Coquillage', 90, 144000), ('Son de riz', 70, 20000), ('Sel', 5, 10000)]:
            FeedPurchase.objects.create(farm=self.farm, date=d, feed_type=name, quantity_kg=kg, total_price=price)

    def make_mix(self, extra_cost=160000, qty=1000, lot=True):
        body = {
            'farm': self.farm.id, 'lot': self.lot.id if lot else None, 'feed_name': 'Mélange ponte',
            'quantity_produced_kg': qty, 'date': '2026-11-13', 'extra_cost': extra_cost,
            'ingredients': [
                {'material_name': 'Maïs', 'quantity_used_kg': 600}, {'material_name': 'Concentre', 'quantity_used_kg': 150},
                {'material_name': 'Poisson', 'quantity_used_kg': 90}, {'material_name': 'Coquillage', 'quantity_used_kg': 90},
                {'material_name': 'Son de riz', 'quantity_used_kg': 70}, {'material_name': 'Sel', 'quantity_used_kg': 5},
            ],
        }
        r = self.api.post('/api/feed-preparations/', body, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r

    def test_mix_cost_matches_farmer_note(self):
        r = self.make_mix()
        # 4 344 000 d'ingrédients + 160 000 machine/fret = 4 504 000 → 4 504 F/kg
        self.assertEqual(Decimal(r.data['ingredients_cost']), Decimal('4344000.00'))
        self.assertEqual(Decimal(r.data['total_cost']), Decimal('4504000.00'))
        self.assertEqual(Decimal(r.data['cost_per_kg']), Decimal('4504.00'))
        self.assertTrue(r.data['cost_complete'])

    def test_distribution_gets_cost(self):
        self.make_mix()
        r = self.api.post('/api/feeds/', {'lot': self.lot.id, 'date': '2026-11-14', 'feed_type': 'Mélange ponte',
                                          'quantity_kg': 100, 'cost': 0}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Feed.objects.get(id=r.data['id']).cost, Decimal('450400.00'))

    def test_purchase_fees_raise_unit_cost(self):
        # 1 000 kg à 1 600 000 + 80 000 de transport (inclus dans le total)
        r = self.api.post('/api/feed-purchases/', {'farm': self.farm.id, 'date': '2026-11-11', 'feed_type': 'Coquillage',
                                                   'quantity_kg': 1000, 'total_price': 1680000, 'fees': 80000}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        from .costing import material_unit_cost
        # (144 000 + 1 680 000) / (90 + 1 000) kg
        self.assertAlmostEqual(float(material_unit_cost(self.farm, 'Coquillage')), 1824000 / 1090, places=2)
        # Une seule dépense, frais compris
        self.assertEqual(Expense.objects.get(feed_purchase_origin__id=r.data['id']).amount, Decimal('1680000.00'))

    def test_fees_cannot_exceed_total(self):
        r = self.api.post('/api/feed-purchases/', {'farm': self.farm.id, 'date': '2026-11-11', 'feed_type': 'Sel',
                                                   'quantity_kg': 10, 'total_price': 20000, 'fees': 25000}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_finance_counts_only_real_money(self):
        before = self.api.get(f'/api/farms/statistics/?farm={self.farm.id}').data['summary']['total_expenses']
        self.make_mix()
        self.api.post('/api/feeds/', {'lot': self.lot.id, 'date': '2026-11-14', 'feed_type': 'Mélange ponte',
                                      'quantity_kg': 100, 'cost': 0}, format='json')
        after = self.api.get(f'/api/farms/statistics/?farm={self.farm.id}').data['summary']['total_expenses']
        # Analyse uniquement : ni le coût du mélange, ni ses frais de préparation,
        # ni celui de la distribution ne s'ajoutent à la Finance.
        self.assertEqual(after - before, 0)

    def test_preparation_fees_create_no_expense(self):
        n = Expense.objects.count()
        self.make_mix(extra_cost=160000)
        self.assertEqual(Expense.objects.count(), n)

    def test_cost_breakdown_endpoint(self):
        r = self.make_mix()
        b = self.api.get(f"/api/feed-preparations/{r.data['id']}/cost/").data
        mais = next(x for x in b['ingredients'] if x['material_name'] == 'Maïs')
        self.assertEqual(mais['unit_cost'], 2700)
        self.assertEqual(mais['cost'], 1620000)
        self.assertEqual(b['extra_cost'], 160000)
        self.assertEqual(b['cost_per_kg'], 4504)

    def test_price_change_updates_mix_and_distribution(self):
        self.make_mix(extra_cost=0)
        self.api.post('/api/feeds/', {'lot': self.lot.id, 'date': '2026-11-14', 'feed_type': 'Mélange ponte',
                                      'quantity_kg': 100, 'cost': 0}, format='json')
        mais = FeedPurchase.objects.get(feed_type='Maïs')
        mais.total_price = 1800000  # erreur de prix corrigée : 3 000 F/kg au lieu de 2 700
        mais.save()
        prep = FeedPreparation.objects.get(feed_name='Mélange ponte')
        self.assertEqual(prep.total_cost, Decimal('4524000.00'))  # +180 000
        self.assertEqual(Feed.objects.get().cost, Decimal('452400.00'))

    def test_unknown_price_flags_incomplete(self):
        r = self.api.post('/api/feed-preparations/', {
            'farm': self.farm.id, 'feed_name': 'Test', 'quantity_produced_kg': 10, 'date': '2026-11-13',
            'ingredients': [{'material_name': 'Maïs', 'quantity_used_kg': 10}],
        }, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        from .models import StockAdjustment
        StockAdjustment.objects.create(farm=self.farm, item_type='FEED', item_name='Tourteau', quantity_delta=50, date=date(2026, 11, 1))
        r = self.api.post('/api/feed-preparations/', {
            'farm': self.farm.id, 'feed_name': 'Test2', 'quantity_produced_kg': 10, 'date': '2026-11-13',
            'ingredients': [{'material_name': 'Tourteau', 'quantity_used_kg': 10}],
        }, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertFalse(r.data['cost_complete'])
