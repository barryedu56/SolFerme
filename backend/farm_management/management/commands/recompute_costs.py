"""Recalcule le coût de tous les mélanges puis des distributions (analyse).
À lancer une fois après la mise en place des coûts, ou en cas de doute :
    python manage.py recompute_costs
Sans effet sur la Finance."""
from django.core.management.base import BaseCommand

from farm_management.costing import refresh_all_costs
from farm_management.models import FeedPreparation, Feed


class Command(BaseCommand):
    help = "Recalcule le coût des mélanges et des distributions (analyse, sans effet Finance)."

    def handle(self, *args, **options):
        refresh_all_costs()
        n_prep = FeedPreparation.objects.filter(total_cost__isnull=False).count()
        n_incomplete = FeedPreparation.objects.filter(cost_complete=False).count()
        n_feed = Feed.objects.filter(cost__gt=0).count()
        self.stdout.write(self.style.SUCCESS(
            f"Coûts recalculés : {n_prep} mélange(s) ({n_incomplete} incomplet(s)), {n_feed} distribution(s) chiffrée(s)."
        ))
