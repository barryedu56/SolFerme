"""Production automatique + pause/reprise des enregistrements automatiques."""
from datetime import date, timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .automation import run_production_plan, run_all
from .models import (User, Farm, Lot, Production, ProductionPlan, FeedPurchase, FeedPreparation,
                     FeedPreparationIngredient, Feed)

TODAY = date(2026, 12, 4)


class ProductionPlanTestCase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(email='o@ex.com', name='O', password='pw', role='PROPRIETAIRE')
        self.farm = Farm.objects.create(owner=self.owner, name='TELLA', capacity=5000)
        self.lot = Lot.objects.create(farm=self.farm, name='Salle B', breed='ISA', initial_quantity=1000,
                                      current_quantity=991, purchase_date=date(2026, 5, 24), purchase_price=0)
        self.api = APIClient(); self.api.force_authenticate(self.owner)

    def plan(self, rate='17.5', start=date(2026, 12, 1)):
        return ProductionPlan.objects.create(farm=self.farm, lot=self.lot, daily_casiers=rate, start_date=start,
                                             created_by=self.owner)

    def test_fractional_rate_is_carried(self):
        p = self.plan()
        self.assertEqual(run_production_plan(p, TODAY), 4)  # 1→4 décembre
        got = list(Production.objects.filter(plan=p).order_by('date').values_list('casiers_produits', flat=True))
        self.assertEqual(got, [17, 18, 17, 18])  # moyenne 17,5
        self.assertTrue(all(pr.note == 'Production automatique' for pr in Production.objects.filter(plan=p)))

    def test_idempotent_and_cancel_not_recreated(self):
        p = self.plan()
        run_production_plan(p, TODAY)
        pr = Production.objects.filter(plan=p).first()
        pr.status = 'ANNULEE'; pr.save()
        p.refresh_from_db(); p.last_run_date = None; p.save()
        run_production_plan(p, TODAY)
        self.assertEqual(Production.objects.filter(plan=p).count(), 4)

    def test_change_rate_applies_from_next_days(self):
        p = self.plan(rate='17', start=TODAY - timedelta(days=1))
        run_production_plan(p, TODAY - timedelta(days=1))
        p.refresh_from_db(); p.daily_casiers = 20; p.save()
        run_production_plan(p, TODAY)
        got = list(Production.objects.filter(plan=p).order_by('date').values_list('casiers_produits', flat=True))
        self.assertEqual(got, [17, 20])

    def test_api_validation(self):
        bad = self.api.post('/api/production-plans/', {'lot': self.lot.id, 'daily_casiers': 40,
                                                       'start_date': str(timezone.localdate())}, format='json')
        self.assertEqual(bad.status_code, 400)  # 1 200 œufs > 991 poules
        ok = self.api.post('/api/production-plans/', {'lot': self.lot.id, 'daily_casiers': '17.5',
                                                      'start_date': str(timezone.localdate())}, format='json')
        self.assertEqual(ok.status_code, 201, ok.content)
        self.assertEqual(Production.objects.filter(plan_id=ok.data['id']).count(), 1)  # aujourd'hui, tout de suite
        dup = self.api.post('/api/production-plans/', {'lot': self.lot.id, 'daily_casiers': 10,
                                                       'start_date': str(timezone.localdate())}, format='json')
        self.assertEqual(dup.status_code, 400)  # un seul plan par salle

    def test_pause_resume_skips_paused_days(self):
        today = timezone.localdate()
        r = self.api.post('/api/production-plans/', {'lot': self.lot.id, 'daily_casiers': 10,
                                                     'start_date': str(today - timedelta(days=5))}, format='json')
        pid = r.data['id']
        self.assertEqual(Production.objects.filter(plan_id=pid).count(), 6)
        self.assertEqual(self.api.patch(f'/api/production-plans/{pid}/', {'status': 'PAUSED'}, format='json').status_code, 200)
        # Pause de 3 jours simulée : dernier passage il y a 3 jours.
        ProductionPlan.objects.filter(id=pid).update(last_run_date=today - timedelta(days=3))
        Production.objects.filter(plan_id=pid, date__gt=today - timedelta(days=3)).delete()
        run_all()
        self.assertEqual(Production.objects.filter(plan_id=pid).count(), 3)  # en pause : rien
        self.assertEqual(self.api.patch(f'/api/production-plans/{pid}/', {'status': 'ACTIVE'}, format='json').status_code, 200)
        # Reprise : seulement aujourd'hui, les jours de pause ne sont pas rattrapés.
        dates = set(Production.objects.filter(plan_id=pid).values_list('date', flat=True))
        self.assertIn(today, dates)
        self.assertNotIn(today - timedelta(days=1), dates)
        self.assertNotIn(today - timedelta(days=2), dates)

    def test_ended_plan_cannot_be_edited(self):
        r = self.api.post('/api/production-plans/', {'lot': self.lot.id, 'daily_casiers': 10,
                                                     'start_date': str(timezone.localdate())}, format='json')
        self.api.delete(f"/api/production-plans/{r.data['id']}/")
        self.assertEqual(self.api.patch(f"/api/production-plans/{r.data['id']}/", {'status': 'ACTIVE'}, format='json').status_code, 400)

    def test_feed_plan_pause(self):
        FeedPurchase.objects.create(farm=self.farm, date=date(2026, 11, 1), feed_type='Maïs', quantity_kg=1000, total_price=2700000)
        prep = FeedPreparation.objects.create(farm=self.farm, lot=self.lot, feed_name='Ponte', quantity_produced_kg=500,
                                              date=date(2026, 11, 13))
        FeedPreparationIngredient.objects.create(preparation=prep, material_name='Maïs', quantity_used_kg=500)
        r = self.api.post('/api/feed-plans/', {'lot': self.lot.id, 'feed_name': 'Ponte', 'daily_qty_kg': 50,
                                               'times': '00:00', 'start_date': str(timezone.localdate() + timedelta(days=1))},
                          format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.api.patch(f"/api/feed-plans/{r.data['id']}/", {'status': 'PAUSED'}, format='json').status_code, 200)
        self.assertEqual(self.api.patch(f"/api/feed-plans/{r.data['id']}/", {'daily_qty_kg': 60}, format='json').status_code, 200)
        self.assertEqual(Feed.objects.filter(plan_id=r.data['id']).count(), 0)

    def test_daily_sheet_shows_auto_production(self):
        self.api.post('/api/production-plans/', {'lot': self.lot.id, 'daily_casiers': 17,
                                                 'start_date': str(timezone.localdate())}, format='json')
        s = self.api.get(f'/api/lots/{self.lot.id}/daily/').data
        self.assertTrue(s['production']['auto'])
        self.assertEqual(s['production']['casiers'], 17)
        self.assertEqual(s['production_plans'][0]['daily_casiers'], 17)


class ProductionPlanManualDayTestCase(ProductionPlanTestCase):
    def test_manual_day_is_not_doubled(self):
        Production.objects.create(lot=self.lot, date=date(2026, 12, 2), casiers_produits=99, casiers_vendables=99)
        p = self.plan(rate='22')
        run_production_plan(p, TODAY)
        auto_days = set(Production.objects.filter(plan=p).values_list('date', flat=True))
        self.assertNotIn(date(2026, 12, 2), auto_days)          # saisi à la main ce jour-là
        self.assertEqual(len(auto_days), 3)                     # 1, 3 et 4 décembre
        self.assertEqual(Production.objects.filter(lot=self.lot, date=date(2026, 12, 2)).count(), 1)


class ClientUuidDedupTestCase(ProductionPlanTestCase):
    """Même saisie envoyée deux fois avec le même client_uuid (réponse perdue,
    puis renvoi par la file hors ligne) → une seule production."""
    def test_same_uuid_twice_creates_once(self):
        body = {'lot': self.lot.id, 'date': '2026-12-04', 'casiers_produits': 99, 'casiers_vendables': 99,
                'oeufs_casses': 0, 'client_uuid': '3ed12e20-c7f9-456e-8f7f-9477e41f919a'}
        r1 = self.api.post('/api/productions/', body, format='json')
        r2 = self.api.post('/api/productions/', body, format='json')
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.data['id'], r2.data['id'])
        self.assertEqual(Production.objects.filter(lot=self.lot, date=date(2026, 12, 4)).count(), 1)
