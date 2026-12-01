"""Exécute les opérations automatiques dues (distributions planifiées, charges
journalières). Idempotent : peut tourner toutes les 10 minutes.
    python manage.py run_auto_operations"""
from django.core.management.base import BaseCommand

from farm_management.automation import run_all


class Command(BaseCommand):
    help = "Distributions automatiques et charges journalières dues."

    def handle(self, *args, **options):
        feeds, charges = run_all()
        if feeds or charges:
            self.stdout.write(f"{feeds} distribution(s) auto, {charges} charge(s) journalière(s) créée(s).")
