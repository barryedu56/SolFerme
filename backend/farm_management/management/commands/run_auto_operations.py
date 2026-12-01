"""Exécute les distributions et productions automatiques dues. Idempotent : peut tourner toutes les 10 minutes.
    python manage.py run_auto_operations"""
from django.core.management.base import BaseCommand

from farm_management.automation import run_all


class Command(BaseCommand):
    help = "Distributions et productions automatiques dues."

    def handle(self, *args, **options):
        feeds = run_all()
        if feeds:
            self.stdout.write(f"{feeds} enregistrement(s) automatique(s) créé(s).")
