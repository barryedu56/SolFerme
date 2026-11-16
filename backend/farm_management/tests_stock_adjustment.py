"""Ajustements de stock (« modifier le stock » depuis l'écran Stock)."""
from datetime import date

from django.test import TestCase
from rest_framework.test import APIClient

from .models import (
    User, Farm, Lot, HealthPurchase, HealthRecord, HealthInventory,
    FeedPurchase, FeedInventory, StockAdjustment, Expense, ActivityLog,
)


class StockAdjustmentTestCase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(email='o@ex.com', name='O', password='pw', role='PROPRIETAIRE')
        self.other = User.objects.create_user(email='x@ex.com', name='X', password='pw', role='PROPRIETAIRE')
        self.farm = Farm.objects.create(owner=self.owner, name='Ferme', capacity=5000)
        self.lot = Lot.objects.create(farm=self.farm, name='Salle A', breed='ISA', initial_quantity=100,
                                      current_quantity=100, purchase_date=date(2026, 9, 1), purchase_price=1000)
        HealthPurchase.objects.create(farm=self.farm, date=date(2026, 9, 1), product_name='Tylosine',
                                      quantity=20, unit='Dose', total_price=100000, product_type='vaccins')
        HealthRecord.objects.create(lot=self.lot, type='vaccins', product_name='Tylosine', date=date(2026, 9, 5),
                                    cost=0, quantity=5, unit='Dose')
        FeedPurchase.objects.create(farm=self.farm, date=date(2026, 9, 1), feed_type='Maïs', quantity_kg=100, total_price=270000)
        self.api = APIClient()
        self.api.force_authenticate(self.owner)

    def stock(self, kind='HEALTH', name='Tylosine'):
        if kind == 'HEALTH':
            return float(HealthInventory.objects.get(farm=self.farm, product_name=name).quantity)
        return float(FeedInventory.objects.get(farm=self.farm, feed_type=name).quantity_kg)

    def post(self, **kw):
        body = {'farm': self.farm.id, 'item_type': 'HEALTH', 'item_name': 'Tylosine', 'date': '2026-11-16', 'reason': 'Inventaire'}
        body.update(kw)
        return self.api.post('/api/stock-adjustments/', body, format='json')

    def test_remove_and_add_change_stock(self):
        self.assertEqual(self.stock(), 15)
        r = self.post(quantity_delta=-3, reason='Flacons cassés')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.stock(), 12)
        r = self.post(quantity_delta=8)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.stock(), 20)

    def test_feed_raw_material_adjustment(self):
        r = self.post(item_type='FEED', item_name='Maïs', quantity_delta=-40)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.stock('FEED', 'Maïs'), 60)

    def test_adjustment_survives_later_operations(self):
        self.post(quantity_delta=-3)
        HealthRecord.objects.create(lot=self.lot, type='vaccins', product_name='Tylosine', date=date(2026, 11, 17),
                                    cost=0, quantity=2, unit='Dose')
        self.assertEqual(self.stock(), 10)  # 20 − 5 − 3 − 2 : l'ajustement n'est pas écrasé par le recalcul

    def test_cannot_remove_more_than_available(self):
        r = self.post(quantity_delta=-16)
        self.assertEqual(r.status_code, 400)
        self.assertIn('négatif', str(r.content.decode()))
        self.assertEqual(self.stock(), 15)

    def test_later_usage_checked_against_adjusted_stock(self):
        self.post(quantity_delta=-10)  # reste 5
        from .serializers import validate_inventory_integrity
        mock = HealthRecord(date=date(2026, 11, 20), quantity=6)
        ok, _ = validate_inventory_integrity(self.farm, 'HEALTH', 'Tylosine', mock_item=mock, is_purchase=False)
        self.assertFalse(ok)

    def test_cancel_restores_stock_and_is_guarded(self):
        r = self.post(quantity_delta=-3)
        adj_id = r.data['id']
        self.assertEqual(self.api.delete(f'/api/stock-adjustments/{adj_id}/').status_code, 204)
        self.assertEqual(self.stock(), 15)
        # Un ajout puis une consommation qui en dépend : annuler l'ajout est refusé.
        r = self.post(quantity_delta=10)
        add_id = r.data['id']
        HealthRecord.objects.create(lot=self.lot, type='vaccins', product_name='Tylosine', date=date(2026, 11, 18),
                                    cost=0, quantity=20, unit='Dose')
        self.assertEqual(self.api.delete(f'/api/stock-adjustments/{add_id}/').status_code, 400)

    def test_no_financial_impact_and_activity_logged(self):
        before = Expense.objects.count()
        self.post(quantity_delta=-1)
        self.assertEqual(Expense.objects.count(), before)
        self.assertTrue(ActivityLog.objects.filter(action='Ajustement Stock').exists())

    def test_zero_and_foreign_farm_refused(self):
        self.assertEqual(self.post(quantity_delta=0).status_code, 400)
        api = APIClient(); api.force_authenticate(self.other)
        r = api.post('/api/stock-adjustments/', {'farm': self.farm.id, 'item_type': 'HEALTH', 'item_name': 'Tylosine',
                                                 'quantity_delta': 5, 'date': '2026-11-16'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_cannot_edit(self):
        r = self.post(quantity_delta=-1)
        self.assertEqual(self.api.patch(f"/api/stock-adjustments/{r.data['id']}/", {'quantity_delta': -2}, format='json').status_code, 405)
