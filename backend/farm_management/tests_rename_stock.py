"""Renommer un achat ne laisse plus de stock fantôme sous l'ancien nom."""
from datetime import date

from django.test import TestCase
from rest_framework.test import APIClient

from .models import User, Farm, Lot, HealthPurchase, HealthInventory, FeedInventory, HealthRecord


class RenamePurchaseTestCase(TestCase):
    def setUp(self):
        self.u = User.objects.create_user(email='o@ex.com', name='O', password='pw', role='PROPRIETAIRE')
        self.farm = Farm.objects.create(owner=self.u, name='F', capacity=5000)
        self.api = APIClient(); self.api.force_authenticate(self.u)

    def test_health_rename(self):
        r = self.api.post('/api/health-purchases/', {'farm': self.farm.id, 'date': '2026-06-21', 'product_name': 'Ashley 95%',
                                                     'quantity': 1, 'unit': 'Flacon', 'total_price': 600000, 'product_type': 'Autre'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.api.patch(f"/api/health-purchases/{r.data['id']}/", {'product_name': 'Ashokly 95%'}, format='json')
        names = set(HealthInventory.objects.filter(farm=self.farm).values_list('product_name', flat=True))
        self.assertEqual(names, {'Ashokly 95%'})

    def test_feed_rename(self):
        r = self.api.post('/api/feed-purchases/', {'farm': self.farm.id, 'date': '2026-06-21', 'feed_type': 'Mais',
                                                   'quantity_kg': 100, 'total_price': 270000}, format='json')
        self.api.patch(f"/api/feed-purchases/{r.data['id']}/", {'feed_type': 'Maïs'}, format='json')
        self.assertEqual(set(FeedInventory.objects.filter(farm=self.farm).values_list('feed_type', flat=True)), {'Maïs'})

    def test_used_product_kept_at_zero(self):
        lot = Lot.objects.create(farm=self.farm, name='S', breed='ISA', initial_quantity=10, current_quantity=10,
                                 purchase_date=date(2026, 1, 1), purchase_price=0)
        p = HealthPurchase.objects.create(farm=self.farm, date=date(2026, 6, 1), product_name='Vaccin X', quantity=5, total_price=5000)
        HealthRecord.objects.create(lot=lot, type='vaccin', product_name='Vaccin X', date=date(2026, 6, 2), cost=0, quantity=1)
        p.product_name = 'Vaccin Y'; p.save()
        self.assertTrue(HealthInventory.objects.filter(farm=self.farm, product_name='Vaccin X').exists())  # historique de soins
