"""Plan de distribution automatique et charges journalières."""
from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from .automation import run_all, run_feed_plan
from .models import (User, Farm, Lot, FeedPurchase, FeedPreparation, FeedPreparationIngredient, Feed,
                     FeedPlan, PreparedFeedInventory, Expense, RecurringCharge)

TODAY = date(2026, 11, 20)


class AutomationTestCase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(email='o@ex.com', name='O', password='pw', role='PROPRIETAIRE')
        self.farm = Farm.objects.create(owner=self.owner, name='TELLA', capacity=5000)
        self.lot = Lot.objects.create(farm=self.farm, name='Salle B', breed='ISA', initial_quantity=1000,
                                      current_quantity=991, purchase_date=date(2026, 5, 24), purchase_price=0)
        FeedPurchase.objects.create(farm=self.farm, date=date(2026, 11, 1), feed_type='Maïs', quantity_kg=1000, total_price=2700000)
        prep = FeedPreparation.objects.create(farm=self.farm, lot=self.lot, feed_name='Ponte', quantity_produced_kg=350, date=date(2026, 11, 13))
        FeedPreparationIngredient.objects.create(preparation=prep, material_name='Maïs', quantity_used_kg=350)
        self.api = APIClient(); self.api.force_authenticate(self.owner)

    def stock(self):
        return float(PreparedFeedInventory.objects.get(farm=self.farm, lot=self.lot, feed_name='Ponte').quantity_kg)

    def plan(self, start=date(2026, 11, 18), qty=100, end=None):
        return FeedPlan.objects.create(farm=self.farm, lot=self.lot, feed_name='Ponte', daily_qty_kg=qty,
                                       start_date=start, end_date=end, created_by=self.owner)

    def test_daily_distribution_and_catch_up(self):
        p = self.plan()
        self.assertEqual(run_feed_plan(p, TODAY), 3)  # 18, 19, 20
        self.assertEqual(self.stock(), 50)
        self.assertEqual(Feed.objects.filter(plan=p).count(), 3)
        self.assertTrue(all(f.note == 'Distribution automatique' for f in Feed.objects.filter(plan=p)))
        self.assertGreater(Feed.objects.filter(plan=p).first().cost, 0)  # chiffrée (analyse)

    def test_idempotent(self):
        p = self.plan()
        run_feed_plan(p, TODAY)
        p.refresh_from_db()
        self.assertEqual(run_feed_plan(p, TODAY), 0)
        self.assertEqual(Feed.objects.filter(plan=p).count(), 3)

    def test_insufficient_stock_skips_day_and_reports(self):
        p = self.plan(start=date(2026, 11, 17))  # 4 jours × 100 = 400 > 350
        self.assertEqual(run_feed_plan(p, TODAY), 3)
        p.refresh_from_db()
        self.assertIn('insuffisant', p.last_message)
        self.assertEqual(self.stock(), 50)

    def test_cancelled_auto_distribution_not_recreated(self):
        p = self.plan(start=TODAY)
        run_feed_plan(p, TODAY)
        f = Feed.objects.get(plan=p)
        f.status = 'ANNULEE'; f.save()
        p.refresh_from_db(); p.last_run_date = None; p.save()
        run_feed_plan(p, TODAY)
        self.assertEqual(Feed.objects.filter(plan=p).count(), 1)

    def test_end_date_stops_plan(self):
        p = self.plan(start=date(2026, 11, 18), end=date(2026, 11, 19))
        self.assertEqual(run_feed_plan(p, TODAY), 2)
        p.refresh_from_db()
        self.assertEqual(p.status, 'ENDED')

    def test_two_distributions_per_day_split_quantity(self):
        p = self.plan(start=TODAY, qty=100)
        p.times = '07:00,16:00'; p.save()
        from datetime import time
        self.assertEqual(run_feed_plan(p, TODAY, now_time=time(12, 0)), 1)   # 16:00 pas encore arrivée
        p.refresh_from_db()
        self.assertIsNone(p.last_run_date)                                     # journée pas finie
        self.assertEqual(run_feed_plan(p, TODAY, now_time=time(17, 0)), 1)
        feeds = list(Feed.objects.filter(plan=p).order_by('time'))
        self.assertEqual([str(f.time)[:5] for f in feeds], ['07:00', '16:00'])
        self.assertEqual([float(f.quantity_kg) for f in feeds], [50.0, 50.0])
        self.assertEqual(self.stock(), 250)

    def test_times_validation(self):
        bad = self.api.post('/api/feed-plans/', {'lot': self.lot.id, 'feed_name': 'Ponte', 'daily_qty_kg': 100,
                                                 'times': '25:00', 'start_date': str(date.today())}, format='json')
        self.assertEqual(bad.status_code, 400)
        ok = self.api.post('/api/feed-plans/', {'lot': self.lot.id, 'feed_name': 'Ponte', 'daily_qty_kg': 100,
                                                'times': '16h00, 7:30', 'start_date': str(date.today() + timedelta(days=1))}, format='json')
        self.assertEqual(ok.status_code, 201, ok.content)
        self.assertEqual(ok.data['times'], '07:30,16:00')

    def test_api_create_runs_immediately_and_stop(self):
        r = self.api.post('/api/feed-plans/', {'lot': self.lot.id, 'feed_name': 'Ponte', 'daily_qty_kg': 100,
                                               'times': '00:00', 'start_date': str(date.today())}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Feed.objects.filter(plan_id=r.data['id']).count(), 1)
        self.assertEqual(self.api.delete(f"/api/feed-plans/{r.data['id']}/").status_code, 204)
        self.assertEqual(FeedPlan.objects.get(id=r.data['id']).status, 'ENDED')
        r = self.api.post('/api/feed-plans/', {'lot': self.lot.id, 'feed_name': 'Inconnu', 'daily_qty_kg': 10,
                                               'start_date': str(date.today())}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_recurring_charge_creates_no_expense(self):
        n = Expense.objects.count()
        r = self.api.post('/api/recurring-charges/', {'farm': self.farm.id, 'lot': self.lot.id,
                                                      'category': "Main d'œuvre", 'description': 'Salaire employés',
                                                      'amount': 100000, 'start_date': str(date.today() - timedelta(days=2))},
                          format='json')
        self.assertEqual(r.status_code, 201, r.content)
        run_all()
        self.assertEqual(Expense.objects.count(), n)  # analyse seulement
        self.api.delete(f"/api/recurring-charges/{r.data['id']}/")
        c = RecurringCharge.objects.get(id=r.data['id'])
        self.assertEqual(c.status, 'ENDED')
        self.assertEqual(c.end_date, date.today())
