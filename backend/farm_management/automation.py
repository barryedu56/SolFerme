"""Opérations automatiques journalières (plan de distribution, charges).

Appelé par la commande `run_auto_operations` (scheduler, toutes les 10 min) et
juste après la création d'un plan/d'une charge. IDEMPOTENT : chaque jour n'est
traité qu'une fois (contraintes uniques plan+date / charge+date, last_run_date),
le relancer ne crée jamais de doublon. Rattrape les jours manqués (serveur
arrêté, plan créé avec une date de début passée).
"""
import datetime

from django.db import IntegrityError, transaction
from django.utils import timezone

ONE_DAY = datetime.timedelta(days=1)


def _days(obj, today):
    start = obj.start_date
    if obj.last_run_date and obj.last_run_date + ONE_DAY > start:
        start = obj.last_run_date + ONE_DAY
    end = today if not obj.end_date else min(today, obj.end_date)
    d = start
    while d <= end:
        yield d
        d += ONE_DAY


def _log(user, farm, lot, action, related_id, description):
    from .models import ActivityLog
    if user is None:
        return
    ActivityLog.objects.create(user=user, farm=farm, lot=lot, action=action, module='Alimentation',
                               related_id=related_id, description=description)


def run_feed_plan(plan, today=None):
    """Crée les distributions dues d'un plan. Renvoie le nombre créé."""
    from .models import Feed, FeedPreparation
    from .serializers import validate_prepared_feed_integrity
    today = today or timezone.localdate()
    if plan.status != 'ACTIVE':
        return 0
    lot = plan.lot
    if lot.status != 'ACTIF':
        plan.status = 'ENDED'
        plan.last_message = "Salle terminée ou archivée : plan arrêté."
        plan.save(update_fields=['status', 'last_message', 'updated_at'])
        return 0

    created = 0
    message = plan.last_message
    for day in _days(plan, today):
        if day < lot.purchase_date:
            plan.last_run_date = day
            continue
        if not Feed.objects.filter(plan=plan, date=day).exists():
            # Même routage que le stock : réserve du lot si elle existe, sinon stock général.
            has_reserve = FeedPreparation.objects.filter(
                farm=lot.farm, lot=lot, feed_name=plan.feed_name, status='ACTIVE'
            ).exists()
            mock = Feed(lot=lot, date=day, feed_type=plan.feed_name, quantity_kg=plan.daily_qty_kg)
            ok, err = validate_prepared_feed_integrity(
                lot.farm, plan.feed_name, mock_item=mock, is_prod=False, lot=lot if has_reserve else None
            )
            if ok:
                try:
                    with transaction.atomic():
                        feed = Feed.objects.create(
                            lot=lot, date=day, feed_type=plan.feed_name, quantity_kg=plan.daily_qty_kg,
                            bags_count=0, cost=0, note='Distribution automatique', plan=plan,
                            created_by=plan.created_by,
                        )
                    created += 1
                    message = ''
                    _log(plan.created_by, lot.farm, lot, 'Distribution automatique', feed.id,
                         f"Distribution auto : {plan.daily_qty_kg} kg de {plan.feed_name} ({lot.name})")
                except IntegrityError:
                    pass  # déjà créée par une exécution concurrente
            else:
                new_message = f"{day.strftime('%d/%m/%Y')} : stock de « {plan.feed_name} » insuffisant, distribution non faite."
                if new_message != message:
                    _log(plan.created_by, lot.farm, lot, 'Distribution auto non faite', plan.id, new_message)
                message = new_message
        plan.last_run_date = day

    if plan.end_date and today >= plan.end_date:
        plan.status = 'ENDED'
    plan.last_message = message[:255]
    plan.save(update_fields=['last_run_date', 'last_message', 'status', 'updated_at'])
    return created


def run_recurring_charge(charge, today=None):
    """Crée les dépenses journalières dues d'une charge. Renvoie le nombre créé."""
    from .models import Expense
    today = today or timezone.localdate()
    if charge.status != 'ACTIVE':
        return 0
    created = 0
    for day in _days(charge, today):
        if not Expense.objects.filter(recurring=charge, date=day).exists():
            try:
                with transaction.atomic():
                    Expense.objects.create(
                        farm=charge.farm, lot=charge.lot, category=charge.category,
                        description=charge.description, amount=charge.amount, date=day,
                        recurring=charge, created_by=charge.created_by,
                    )
                created += 1
            except IntegrityError:
                pass
        charge.last_run_date = day
    if charge.end_date and today >= charge.end_date:
        charge.status = 'ENDED'
    charge.save(update_fields=['last_run_date', 'status', 'updated_at'])
    return created


def run_all(today=None):
    from .models import FeedPlan, RecurringCharge
    today = today or timezone.localdate()
    feeds = charges = 0
    for plan in FeedPlan.objects.filter(status='ACTIVE').select_related('lot', 'lot__farm', 'farm'):
        try:
            feeds += run_feed_plan(plan, today)
        except Exception as exc:  # un plan en erreur ne bloque pas les autres
            print(f"[auto] plan #{plan.id} : {exc}")
    for charge in RecurringCharge.objects.filter(status='ACTIVE').select_related('farm', 'lot'):
        try:
            charges += run_recurring_charge(charge, today)
        except Exception as exc:
            print(f"[auto] charge #{charge.id} : {exc}")
    return feeds, charges
