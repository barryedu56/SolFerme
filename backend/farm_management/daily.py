"""Fiche « Ma journée » d'une salle : tout ce qui s'est passé un jour donné +
une analyse (coût de l'aliment, charges, marge, % de ponte).

LECTURE SEULE : rien n'est créé ni modifié. L'analyse est une estimation qui
n'apparaît pas dans la Finance (la Finance compte l'argent réellement sorti).
"""
import datetime
from decimal import Decimal

from django.db.models import Sum

OEUFS_PAR_CASIER = 30


def _f(value):
    return float(value or 0)


def _health_unit_cost(farm, product_name):
    from .models import HealthPurchase
    agg = HealthPurchase.objects.filter(farm=farm, product_name=product_name, status='ACTIVE').aggregate(
        total=Sum('total_price'), qty=Sum('quantity'))
    if not agg['qty']:
        return None
    return Decimal(agg['total'] or 0) / Decimal(agg['qty'])


def _reference_egg_price(lot, day):
    """Prix moyen d'un casier « normal » vendu (60 derniers jours), d'abord dans
    la salle, sinon dans la ferme. None si aucune vente."""
    from .models import Sale
    since = day - datetime.timedelta(days=60)
    for qs in (Sale.objects.filter(lot=lot), Sale.objects.filter(lot__farm=lot.farm)):
        agg = qs.filter(status='ACTIVE', product_type='NORMAL', date__gte=since, date__lte=day).aggregate(
            total=Sum('total_amount'), qty=Sum('quantity'))
        if agg['qty']:
            return Decimal(agg['total'] or 0) / Decimal(agg['qty'])
    return None


def _prepared_stock_for(lot, feed_name):
    from .models import FeedPreparation, PreparedFeedInventory
    has_reserve = FeedPreparation.objects.filter(
        farm=lot.farm, lot=lot, feed_name=feed_name, status='ACTIVE').exists()
    qs = PreparedFeedInventory.objects.filter(farm=lot.farm, feed_name=feed_name)
    qs = qs.filter(lot=lot) if has_reserve else qs.filter(lot__isnull=True)
    return _f(qs.aggregate(total=Sum('quantity_kg'))['total'])


def build_daily_sheet(lot, day, include_money=True):
    from .models import (Production, EggConversion, Feed, HealthRecord, ChickenMovement, Sale, Expense,
                         FeedPlan, RecurringCharge, Lot, ProductionPlan)

    birds = lot.current_quantity or 0

    # ── Production ──
    prods = Production.objects.filter(lot=lot, date=day, status='ACTIVE')
    casiers = prods.aggregate(t=Sum('casiers_produits'))['t'] or 0
    vendables = prods.aggregate(t=Sum('casiers_vendables'))['t'] or 0
    vendables += EggConversion.objects.filter(lot=lot, conversion_date=day, status='ACTIVE',
                                              to_state='VENDABLE').aggregate(t=Sum('quantity'))['t'] or 0
    casses = prods.aggregate(t=Sum('oeufs_casses'))['t'] or 0
    ponte = round(casiers * OEUFS_PAR_CASIER * 100 / birds, 1) if birds else None
    auto_production = prods.filter(plan__isnull=False).exists()

    # ── Alimentation ──
    feeds = sorted(Feed.objects.filter(lot=lot, date=day, status='ACTIVE'),
                   key=lambda f: (f.time is None, f.time or datetime.time(0), f.id))
    feed_rows = [{'id': f.id, 'feed_type': f.feed_type, 'quantity_kg': _f(f.quantity_kg), 'cost': _f(f.cost),
                  'time': f.time.strftime('%H:%M') if f.time else None,
                  'auto': f.plan_id is not None} for f in feeds]
    feed_kg = sum(r['quantity_kg'] for r in feed_rows)
    feed_cost = sum(r['cost'] for r in feed_rows)

    # ── Santé ──
    health_rows, health_cost = [], 0.0
    for h in HealthRecord.objects.filter(lot=lot, date=day, status='ACTIVE').order_by('id'):
        unit = _health_unit_cost(lot.farm, h.product_name)
        cost = float(unit * Decimal(h.quantity)) if unit is not None else 0.0
        health_cost += cost
        health_rows.append({'id': h.id, 'product_name': h.product_name, 'quantity': _f(h.quantity),
                            'unit': h.unit, 'cost': round(cost, 2)})

    # ── Mouvements ──
    movements = {}
    for m in ChickenMovement.objects.filter(lot=lot, date=day, status='ACTIVE'):
        movements[m.type] = movements.get(m.type, 0) + m.quantity

    # ── Ventes du jour (réelles) ──
    sales = Sale.objects.filter(lot=lot, date=day, status='ACTIVE')
    sales_rows = [{'id': s.id, 'product_type': s.product_type, 'quantity': s.quantity, 'total': _f(s.total_amount),
                   'paid': _f(s.amount_paid)} for s in sales]

    # ── Dépenses réelles du jour (Finance) ──
    # Exclus : achats (le stock acheté n'est pas consommé ce jour-là ; la
    # consommation est comptée via le coût des distributions).
    day_expenses = Expense.objects.filter(farm=lot.farm, date=day, status='ACTIVE').filter(
        feed_purchase_origin__isnull=True, health_purchase_origin__isnull=True)
    lot_expenses = [{'id': e.id, 'description': e.description, 'category': e.category, 'amount': _f(e.amount)}
                    for e in day_expenses.filter(lot=lot)]
    common_expenses = [{'id': e.id, 'description': e.description, 'category': e.category, 'amount': _f(e.amount)}
                       for e in day_expenses.filter(lot__isnull=True)]
    farm_birds = Lot.objects.filter(farm=lot.farm, status='ACTIF').aggregate(t=Sum('current_quantity'))['t'] or 0
    share = (birds / farm_birds) if farm_birds else 0
    lot_exp_total = sum(e['amount'] for e in lot_expenses)
    common_total = sum(e['amount'] for e in common_expenses)
    common_share = round(common_total * share, 2)

    # ── Charges journalières (ANALYSE seulement, jamais en Finance) ──
    from django.db.models import Q
    active_charges = RecurringCharge.objects.filter(farm=lot.farm, start_date__lte=day).filter(
        Q(end_date__isnull=True) | Q(end_date__gte=day)).exclude(status='PAUSED')
    charge_rows = []
    charges_cost = 0.0
    for c in active_charges:
        if c.lot_id not in (None, lot.id):
            continue
        part = _f(c.amount) if c.lot_id == lot.id else round(_f(c.amount) * share, 2)
        charges_cost += part
        charge_rows.append({'id': c.id, 'description': c.description, 'amount': _f(c.amount),
                            'counted': part, 'common': c.lot_id is None})

    # ── Analyse (estimation, hors Finance) ──
    price = _reference_egg_price(lot, day)
    revenue = round(float(price) * vendables, 2) if price is not None else None
    total_cost = round(feed_cost + health_cost + lot_exp_total + common_share + charges_cost, 2)
    analysis = {
        'egg_price': round(float(price), 2) if price is not None else None,
        'revenue_estimate': revenue,
        'feed_cost': round(feed_cost, 2),
        'health_cost': round(health_cost, 2),
        'daily_charges': round(charges_cost, 2),
        'daily_charges_detail': charge_rows,
        'lot_expenses': round(lot_exp_total, 2),
        'common_expenses_share': common_share,
        'common_share_pct': round(share * 100, 1),
        'total_cost': total_cost,
        'margin': round(revenue - total_cost, 2) if revenue is not None else None,
        'cost_per_casier': round(total_cost / casiers, 2) if casiers else None,
        'breakeven_casiers': round(total_cost / float(price), 2) if price else None,
    }

    # ── Automatique ──
    plans = []
    for p in FeedPlan.objects.filter(lot=lot, status__in=['ACTIVE', 'PAUSED']).order_by('-created_at'):
        stock = _prepared_stock_for(lot, p.feed_name)
        plans.append({'id': p.id, 'feed_name': p.feed_name, 'daily_qty_kg': _f(p.daily_qty_kg), 'times': p.times,
                      'start_date': p.start_date, 'end_date': p.end_date, 'status': p.status,
                      'last_message': p.last_message, 'stock_kg': stock,
                      'days_left': int(stock // float(p.daily_qty_kg)) if p.daily_qty_kg else None})
    charges = [{'id': c.id, 'description': c.description, 'category': c.category, 'amount': _f(c.amount),
                'lot': c.lot_id, 'start_date': c.start_date, 'end_date': c.end_date, 'status': c.status}
               for c in RecurringCharge.objects.filter(farm=lot.farm, status='ACTIVE').order_by('-created_at')
               if c.lot_id in (None, lot.id)]

    # ── Tendance 7 jours (ponte, aliment) ──
    trend = []
    for i in range(6, -1, -1):
        d = day - datetime.timedelta(days=i)
        c = Production.objects.filter(lot=lot, date=d, status='ACTIVE').aggregate(t=Sum('casiers_produits'))['t'] or 0
        kg = Feed.objects.filter(lot=lot, date=d, status='ACTIVE').aggregate(t=Sum('quantity_kg'))['t'] or 0
        trend.append({'date': d, 'casiers': c, 'ponte': round(c * OEUFS_PAR_CASIER * 100 / birds, 1) if birds else None,
                      'feed_kg': _f(kg)})

    sheet = {
        'date': day, 'lot': {'id': lot.id, 'name': lot.name, 'farm': lot.farm_id, 'farm_name': lot.farm.name,
                             'birds': birds, 'purchase_date': lot.purchase_date},
        'production': {'casiers': casiers, 'vendables': vendables, 'oeufs_casses': casses, 'ponte_pct': ponte,
                       'auto': auto_production},
        'production_plans': [
            {'id': p.id, 'daily_casiers': _f(p.daily_casiers), 'start_date': p.start_date, 'end_date': p.end_date,
             'status': p.status, 'last_message': p.last_message}
            for p in ProductionPlan.objects.filter(lot=lot, status__in=['ACTIVE', 'PAUSED']).order_by('-created_at')
        ],
        'feeds': feed_rows, 'feed_kg': feed_kg,
        'health': health_rows, 'movements': movements, 'sales': sales_rows,
        'expenses': {'lot': lot_expenses, 'common': common_expenses},
        'analysis': analysis, 'plans': plans, 'charges': charges, 'trend': trend,
    }
    if not include_money:
        # Employés : pas de montants (comme les autres écrans financiers).
        sheet.pop('analysis')
        sheet.pop('expenses')
        sheet.pop('charges')
        sheet['sales'] = [{'id': s['id'], 'product_type': s['product_type'], 'quantity': s['quantity']} for s in sales_rows]
        for r in sheet['feeds']:
            r.pop('cost')
        for r in sheet['health']:
            r.pop('cost')
    return sheet
