from datetime import date, timedelta

from django.test import TestCase
from rest_framework.test import APIClient

from .models import User, Farm, Lot, Expense, Production


class WeeklyStatsTestCase(TestCase):
    """Les graphiques « semaine » ne plantent plus quand il y a des données récentes."""
    def test_week_charts(self):
        u = User.objects.create_user(email='o@ex.com', name='O', password='pw', role='PROPRIETAIRE')
        f = Farm.objects.create(owner=u, name='F', capacity=1000)
        lot = Lot.objects.create(farm=f, name='S', breed='ISA', initial_quantity=100, current_quantity=100,
                                 purchase_date=date(2026, 1, 1), purchase_price=0)
        Expense.objects.create(farm=f, category='Divers', description='x', amount=1000, date=date.today())
        Production.objects.create(lot=lot, date=date.today() - timedelta(days=1), casiers_produits=3, casiers_vendables=3)
        api = APIClient(); api.force_authenticate(u)
        for period in ('week', 'month'):
            r = api.get(f'/api/farms/statistics/?period={period}')
            self.assertEqual(r.status_code, 200, period)
            self.assertEqual(r.data['charts']['expenses'][0]['value'], 1000.0)
            self.assertEqual(r.data['charts']['production'][0]['value'], 3.0)
