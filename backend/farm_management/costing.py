"""Calcul des coûts d'alimentation — ANALYSE uniquement.

Rien ici ne crée ni ne modifie de dépense : la Finance compte l'argent réellement
sorti (achats, frais de préparation payés, salaires…). Ce module répond à une
autre question : « combien a coûté ce mélange / cette distribution ? ».

Méthode : coût moyen pondéré (CMP). Le coût au kg d'une matière première =
Σ montants payés / Σ kg achetés (frais d'achat compris, car inclus dans
total_price), pour les achats ACTIFS de la ferme jusqu'à la date du mélange.
S'il n'y en a aucun à cette date (mélange antidaté), on prend tous les achats.

Toutes les écritures se font par QuerySet.update() : aucun signal déclenché,
donc ni recalcul de stock ni boucle.
"""
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Sum

TWO = Decimal('0.01')


def _q(value):
    return Decimal(value).quantize(TWO, rounding=ROUND_HALF_UP)


def material_unit_cost(farm, material_name, as_of=None):
    """Coût moyen au kg d'une matière première, ou None si aucun prix connu."""
    from .models import FeedPurchase
    qs = FeedPurchase.objects.filter(farm=farm, feed_type=material_name, status='ACTIVE')
    scoped = qs.filter(date__lte=as_of) if as_of else qs
    agg = scoped.aggregate(total=Sum('total_price'), qty=Sum('quantity_kg'))
    if not agg['qty'] and as_of:
        agg = qs.aggregate(total=Sum('total_price'), qty=Sum('quantity_kg'))
    if not agg['qty']:
        return None
    return Decimal(agg['total'] or 0) / Decimal(agg['qty'])


def compute_preparation_cost(preparation):
    """Calcule et enregistre le coût d'un mélange. Renvoie (total_cost, cost_per_kg)."""
    from .models import FeedPreparation
    ingredients_cost = Decimal('0')
    complete = True
    for ing in preparation.ingredients.all():
        unit = material_unit_cost(preparation.farm, ing.material_name, preparation.date)
        if unit is None:
            complete = False
            continue
        ingredients_cost += unit * Decimal(ing.quantity_used_kg)
    total = ingredients_cost + Decimal(preparation.extra_cost or 0)
    qty = Decimal(preparation.quantity_produced_kg or 0)
    per_kg = (total / qty) if qty > 0 else None
    FeedPreparation.objects.filter(id=preparation.id).update(
        ingredients_cost=_q(ingredients_cost),
        total_cost=_q(total),
        cost_per_kg=_q(per_kg) if per_kg is not None else None,
        cost_complete=complete,
    )
    return total, per_kg


def prepared_feed_unit_cost(lot, feed_name, as_of=None):
    """Coût moyen au kg de l'aliment préparé distribué à ce lot.

    Même routage que le stock : si le lot a une réserve propre pour ce nom
    (mélange ACTIF rattaché au lot), on prend ses mélanges ; sinon le stock
    général de la ferme (mélanges sans lot). None si aucun coût connu."""
    from .models import FeedPreparation
    base = FeedPreparation.objects.filter(
        farm=lot.farm, feed_name=feed_name, status='ACTIVE', total_cost__isnull=False
    )
    preps = base.filter(lot=lot)
    if not preps.exists():
        preps = base.filter(lot__isnull=True)
    scoped = preps.filter(date__lte=as_of) if as_of else preps
    agg = scoped.aggregate(total=Sum('total_cost'), qty=Sum('quantity_produced_kg'))
    if not agg['qty'] and as_of:
        agg = preps.aggregate(total=Sum('total_cost'), qty=Sum('quantity_produced_kg'))
    if not agg['qty']:
        return None
    return Decimal(agg['total'] or 0) / Decimal(agg['qty'])


def compute_feed_cost(feed):
    """Coût d'une distribution = kg × coût moyen au kg du mélange distribué."""
    from .models import Feed
    unit = prepared_feed_unit_cost(feed.lot, feed.feed_type, feed.date)
    cost = _q(unit * Decimal(feed.quantity_kg)) if unit is not None else Decimal('0')
    Feed.objects.filter(id=feed.id).update(cost=cost)
    return cost


def refresh_feed_costs(farm, feed_name):
    """Recalcule le coût des distributions d'un aliment préparé dans une ferme."""
    from .models import Feed
    for feed in Feed.objects.filter(lot__farm=farm, feed_type=feed_name).select_related('lot', 'lot__farm'):
        compute_feed_cost(feed)


def refresh_costs_for_material(farm, material_name):
    """Après un achat modifié : recalcule les mélanges qui utilisent la matière,
    puis les distributions de ces mélanges."""
    from .models import FeedPreparation
    names = set()
    for prep in FeedPreparation.objects.filter(
        farm=farm, ingredients__material_name=material_name
    ).distinct().select_related('farm'):
        compute_preparation_cost(prep)
        names.add(prep.feed_name)
    for name in names:
        refresh_feed_costs(farm, name)


def refresh_all_costs(farm=None):
    """Recalcule tout (mélanges puis distributions). Utilisé par la commande
    `recompute_costs` (rattrapage de l'historique)."""
    from .models import FeedPreparation, Farm
    farms = [farm] if farm is not None else list(Farm.objects.all())
    for f in farms:
        names = set()
        for prep in FeedPreparation.objects.filter(farm=f).select_related('farm'):
            compute_preparation_cost(prep)
            names.add(prep.feed_name)
        for name in names:
            refresh_feed_costs(f, name)
