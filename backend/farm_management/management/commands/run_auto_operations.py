"""Exécute les distributions planifiées dues. Idempotent : peut tourner toutes les 10 minutes.
    python manage.py run_auto_operations"""
from django.core.management.base import BaseCommand

from farm_management.automation import run_all


class Command(BaseCommand):
    help = "Distributions automatiques dues (plans de distribution)."

    def handle(self, *args, **options):
        feeds = run_all()
        if feeds:
            self.stdout.write(f"{feeds} distribution(s) automatique(s) créée(s).")
