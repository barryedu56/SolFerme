"""Fiche « Ma journée » (lecture seule, analyse hors Finance)."""
from datetime import date, timedelta

from django.test import TestCase
from rest_framework.test import APIClient

from .models import (User, Farm, Lot, Employee, FeedPurchase, Production, Sale, Expense, FeedPlan,
                     RecurringCharge)


class DailySheetTestCase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(email='o@ex.com', name='O', password='pw', role='PROPRIETAIRE')
        self.farm = Farm.objects.create(owner=self.owner, name='TELLA', capacity=5000)
        self.lot = Lot.objects.create(farm=self.farm, name='Salle B', breed='ISA', initial_quantity=1000,
                                      current_quantity=991, purchase_date=date(2026, 5, 24), purchase_price=0)
        self.api = APIClient(); self.api.force_authenticate(self.owner)
        self.day = date.today()
        d0 = self.day - timedelta(days=5)
        for name, kg, price in [('Maïs', 600, 1620000), ('Concentre', 150, 1650000), ('Poisson', 90, 900000),
                                ('Coquillage', 90, 144000), ('Son de riz', 70, 20000), ('Sel', 5, 10000)]:
            FeedPurchase.objects.create(farm=self.farm, date=d0, feed_type=name, quantity_kg=kg, total_price=price)
        r = self.api.post('/api/feed-preparations/', {
            'farm': self.farm.id, 'lot': self.lot.id, 'feed_name': 'Ponte', 'quantity_produced_kg': 1000,
            'date': str(d0), 'extra_cost': 160000,
            'ingredients': [{'material_name': n, 'quantity_used_kg': q} for n, q in
                            [('Maïs', 600), ('Concentre', 150), ('Poisson', 90), ('Coquillage', 90), ('Son de riz', 70), ('Sel', 5)]],
        }, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        # Prix de référence : une vente passée à 40 000 F le casier
        Production.objects.create(lot=self.lot, date=d0, casiers_produits=10, casiers_vendables=10, oeufs_casses=0)
        Sale.objects.create(lot=self.lot, date=d0, product_type='NORMAL', quantity=10, unit_price=40000,
                            total_amount=400000, amount_paid=400000)
        self.api.post('/api/feed-plans/', {'lot': self.lot.id, 'feed_name': 'Ponte', 'daily_qty_kg': 100,
                                           'times': '00:00', 'start_date': str(self.day)}, format='json')
        self.api.post('/api/recurring-charges/', {'farm': self.farm.id, 'lot': self.lot.id, 'category': "Main d'œuvre",
                                                  'description': 'Salaire employés', 'amount': 100000,
                                                  'start_date': str(self.day)}, format='json')
        Production.objects.create(lot=self.lot, date=self.day, casiers_produits=17, casiers_vendables=17, oeufs_casses=0)

    def sheet(self, api=None):
        r = (api or self.api).get(f'/api/lots/{self.lot.id}/daily/?date={self.day}')
        self.assertEqual(r.status_code, 200, r.content)
        return r.data

    def test_day_summary_and_analysis(self):
        s = self.sheet()
        self.assertEqual(s['production']['casiers'], 17)
        self.assertEqual(s['production']['ponte_pct'], 51.5)              # 17×30 / 991
        self.assertEqual(s['feed_kg'], 100)
        self.assertTrue(s['feeds'][0]['auto'])
        a = s['analysis']
        self.assertEqual(a['feed_cost'], 450400)                          # 100 kg × 4 504
        self.assertEqual(a['lot_expenses'], 0)                            # aucune dépense réelle
        self.assertEqual(a['daily_charges'], 100000)                      # salaire : analyse seulement
        self.assertEqual(s['feeds'][0]['time'], '00:00')
        self.assertEqual(a['egg_price'], 40000)
        self.assertEqual(a['revenue_estimate'], 680000)                   # 17 × 40 000
        self.assertEqual(a['total_cost'], 550400)
        self.assertEqual(a['margin'], 129600)
        self.assertEqual(s['plans'][0]['days_left'], 9)                   # 1000 − 100 = 900 kg / 100 kg par jour

    def test_read_only(self):
        n = Expense.objects.count()
        self.sheet(); self.sheet()
        self.assertEqual(Expense.objects.count(), n)

    def test_employee_sees_no_money(self):
        emp_user = User.objects.create_user(email='e@ex.com', name='E', password='pw', role='EMPLOYE')
        emp = Employee.objects.create(user=emp_user, farm=self.farm, position='Ouvrier', salary=0)
        emp.lots.add(self.lot)
        api = APIClient(); api.force_authenticate(emp_user)
        s = self.sheet(api)
        self.assertNotIn('analysis', s)
        self.assertNotIn('cost', s['feeds'][0])
        self.assertEqual(s['production']['casiers'], 17)
