"""Dépense rattachée à une ferme et, facultativement, à une salle."""
from datetime import date

from django.test import TestCase
from rest_framework.test import APIClient

from .models import User, Farm, Lot


class ExpenseLotTestCase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(email='o@ex.com', name='O', password='pw', role='PROPRIETAIRE')
        self.farm = Farm.objects.create(owner=self.owner, name='TELLA', capacity=5000)
        self.other_farm = Farm.objects.create(owner=self.owner, name='Autre', capacity=5000)
        mk = lambda f, n: Lot.objects.create(farm=f, name=n, breed='ISA', initial_quantity=100, current_quantity=100,
                                             purchase_date=date(2026, 9, 1), purchase_price=0)
        self.a, self.b, self.x = mk(self.farm, 'Salle A'), mk(self.farm, 'Salle B'), mk(self.other_farm, 'Salle X')
        self.api = APIClient(); self.api.force_authenticate(self.owner)

    def add(self, amount, lot=None, farm=None):
        return self.api.post('/api/expenses/', {'farm': (farm or self.farm).id, 'lot': lot.id if lot else None,
                                                'category': 'Main d\'œuvre', 'description': 'Salaire',
                                                'amount': amount, 'date': '2026-11-20'}, format='json')

    def other_expenses(self, **params):
        q = '&'.join(f'{k}={v}' for k, v in params.items())
        return self.api.get(f'/api/farms/statistics/?{q}').data['summary']['total_other_expenses']

    def test_lot_view_only_counts_its_expenses(self):
        self.assertEqual(self.add(100000, lot=self.b).status_code, 201)
        self.assertEqual(self.add(30000).status_code, 201)  # commune à la ferme
        self.assertEqual(self.other_expenses(lot=self.b.id), 100000)
        self.assertEqual(self.other_expenses(lot=self.a.id), 0)
        self.assertEqual(self.other_expenses(farm=self.farm.id), 130000)

    def test_lot_must_belong_to_farm(self):
        self.assertEqual(self.add(1000, lot=self.x).status_code, 400)
