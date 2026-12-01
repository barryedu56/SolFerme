"""Opérations automatiques journalières : plan de distribution.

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


def parse_times(raw):
    """« 07:00,16:00 » → [time(7, 0), time(16, 0)] triées, sans doublon."""
    out = set()
    for part in (raw or '').split(','):
        part = part.strip()
        if not part:
            continue
        h, m = part.split(':')
        out.add(datetime.time(int(h), int(m)))
    return sorted(out) or [datetime.time(7, 0)]


def _split(total, n):
    """Répartit `total` kg en n parts (2 décimales), le reste sur la dernière."""
    from decimal import Decimal, ROUND_DOWN
    total = Decimal(total)
    part = (total / n).quantize(Decimal('0.01'), rounding=ROUND_DOWN)
    return [part] * (n - 1) + [total - part * (n - 1)]


def run_feed_plan(plan, today=None, now_time=None):
    """Crée les distributions dues d'un plan (une par heure passée).
    Renvoie le nombre créé."""
    from .models import Feed, FeedPreparation
    from .serializers import validate_prepared_feed_integrity
    now = timezone.localtime()
    today = today or now.date()
    now_time = now_time if now_time is not None else now.time()
    if plan.status != 'ACTIVE':
        return 0
    lot = plan.lot
    if lot.status != 'ACTIF':
        plan.status = 'ENDED'
        plan.last_message = "Salle terminée ou archivée : plan arrêté."
        plan.save(update_fields=['status', 'last_message', 'updated_at'])
        return 0

    slots = parse_times(plan.times)
    quantities = _split(plan.daily_qty_kg, len(slots))
    created = 0
    message = plan.last_message
    for day in _days(plan, today):
        day_complete = True
        if day < lot.purchase_date:
            plan.last_run_date = day
            continue
        for slot, qty in zip(slots, quantities):
            if day == today and slot > now_time:
                day_complete = False  # heure pas encore arrivée : prochain passage
                continue
            if Feed.objects.filter(plan=plan, date=day, time=slot).exists():
                continue
            # Même routage que le stock : réserve du lot si elle existe, sinon stock général.
            has_reserve = FeedPreparation.objects.filter(
                farm=lot.farm, lot=lot, feed_name=plan.feed_name, status='ACTIVE'
            ).exists()
            mock = Feed(lot=lot, date=day, feed_type=plan.feed_name, quantity_kg=qty)
            ok, err = validate_prepared_feed_integrity(
                lot.farm, plan.feed_name, mock_item=mock, is_prod=False, lot=lot if has_reserve else None
            )
            when = f"{day.strftime('%d/%m/%Y')} à {slot.strftime('%H:%M')}"
            if ok:
                try:
                    with transaction.atomic():
                        feed = Feed.objects.create(
                            lot=lot, date=day, time=slot, feed_type=plan.feed_name, quantity_kg=qty,
                            bags_count=0, cost=0, note='Distribution automatique', plan=plan,
                            created_by=plan.created_by,
                        )
                    created += 1
                    message = ''
                    _log(plan.created_by, lot.farm, lot, 'Distribution automatique', feed.id,
                         f"Distribution auto {when} : {qty} kg de {plan.feed_name} ({lot.name})")
                except IntegrityError:
                    pass  # déjà créée par une exécution concurrente
            else:
                new_message = f"{when} : stock de « {plan.feed_name} » insuffisant, distribution non faite."
                if new_message != message:
                    _log(plan.created_by, lot.farm, lot, 'Distribution auto non faite', plan.id, new_message)
                message = new_message
        if day_complete:
            plan.last_run_date = day

    if plan.end_date and today >= plan.end_date and (plan.last_run_date or today) >= plan.end_date:
        plan.status = 'ENDED'
    plan.last_message = message[:255]
    plan.save(update_fields=['last_run_date', 'last_message', 'status', 'updated_at'])
    return created


def run_all(today=None):
    """Plans de distribution actifs. (Les charges journalières ne servent qu'à
    l'analyse du jour : elles ne créent rien.)"""
    from .models import FeedPlan
    created = 0
    for plan in FeedPlan.objects.filter(status='ACTIVE').select_related('lot', 'lot__farm', 'farm'):
        try:
            created += run_feed_plan(plan, today)
        except Exception as exc:  # un plan en erreur ne bloque pas les autres
            print(f"[auto] plan #{plan.id} : {exc}")
    return created
