import re
from django.utils import timezone
from django.db import models, transaction
from django.db.models.signals import post_save, post_delete, pre_save
from django.dispatch import receiver
from django.db.models import Sum, F
from .models import (
    Sale, Feed, HealthRecord, ChickenMovement, Employee,
    Expense, FeedInventory, HealthInventory, FeedPurchase,
    HealthPurchase, Payroll, Lot, HealthAlert, PreparedFeedInventory,
    FeedPreparation, FeedPreparationIngredient, Reminder, Bonus, StockAdjustment
)


def _adjustments_total(farm, item_type, name):
    """Somme signée des ajustements de stock ACTIFS (voir StockAdjustment)."""
    return StockAdjustment.objects.filter(
        farm=farm, item_type=item_type, item_name=name, status='ACTIVE'
    ).aggregate(Sum('quantity_delta'))['quantity_delta__sum'] or 0

# --- HELPERS DE RECALCUL GLOBAL ---

def recalculate_lot_quantity(lot):
    """Recalcule la quantité actuelle de poules (Source de Vérité)."""
    active_movements = lot.movements.filter(status='ACTIVE')
    total_added = active_movements.filter(type='AJOUT').aggregate(Sum('quantity'))['quantity__sum'] or 0
    total_dead = active_movements.filter(type='MORT').aggregate(Sum('quantity'))['quantity__sum'] or 0
    total_sold = active_movements.filter(type='VENTE').aggregate(Sum('quantity'))['quantity__sum'] or 0

    new_quantity = lot.initial_quantity + total_added - total_dead - total_sold
    lot.current_quantity = max(0, new_quantity)

    # Gestion automatique du statut et motif de fin
    if lot.current_quantity == 0 and lot.status == 'ACTIF':
        lot.status = 'TERMINE'
        # Déterminer le motif : analyser les proportions pour éviter les faux positifs
        initial_plus_added = lot.initial_quantity + total_added
        if initial_plus_added > 0:
            sold_ratio = total_sold / initial_plus_added
            dead_ratio = total_dead / initial_plus_added
            if sold_ratio >= 0.5 and total_sold >= total_dead:
                lot.motif_fin = 'VENTE_TOTALE'
            elif dead_ratio >= 0.7:
                lot.motif_fin = 'MORTALITE_TOTALE'
            else:
                lot.motif_fin = 'FIN_ELEVAGE'
        else:
            lot.motif_fin = 'FIN_ELEVAGE'
    elif lot.current_quantity > 0 and lot.status == 'TERMINE':
        # Réactivation automatique si on annule une sortie et qu'il reste des poules
        lot.status = 'ACTIF'
        lot.motif_fin = None

    lot.save(update_fields=['current_quantity', 'status', 'motif_fin'])

def recalculate_feed_inventory(farm, feed_type):
    """Recalcule le stock de matières premières (Raw Materials) — niveau FERME.
    Stock = achats de la ferme − consommation dans les mélanges de la ferme."""
    if farm is None:
        return
    total_purchased = FeedPurchase.objects.filter(
        farm=farm, feed_type=feed_type, status='ACTIVE'
    ).aggregate(Sum('quantity_kg'))['quantity_kg__sum'] or 0

    total_used_in_preparations = FeedPreparationIngredient.objects.filter(
        preparation__farm=farm, material_name=feed_type, preparation__status='ACTIVE'
    ).aggregate(Sum('quantity_used_kg'))['quantity_used_kg__sum'] or 0

    adjusted = _adjustments_total(farm, 'FEED', feed_type)

    # Matière qui n'existe plus nulle part (ex. achat renommé) : pas de ligne fantôme.
    if not FeedPurchase.objects.filter(farm=farm, feed_type=feed_type).exists() \
            and not StockAdjustment.objects.filter(farm=farm, item_type='FEED', item_name=feed_type, status='ACTIVE').exists() \
            and not FeedPreparationIngredient.objects.filter(preparation__farm=farm, material_name=feed_type).exists():
        FeedInventory.objects.filter(farm=farm, feed_type=feed_type).delete()
        return

    inventory, _ = FeedInventory.objects.get_or_create(farm=farm, feed_type=feed_type)
    inventory.quantity_kg = max(0, float(total_purchased) - float(total_used_in_preparations) + float(adjusted))
    inventory.save()

def _lots_with_reserve(farm, feed_name):
    """Lots ayant une réserve d'aliment préparé propre pour ce nom (mélange ACTIVE avec lot)."""
    return list(FeedPreparation.objects.filter(
        farm=farm, feed_name=feed_name, status='ACTIVE', lot__isnull=False
    ).values_list('lot_id', flat=True).distinct())

def recalculate_prepared_feed_inventory(farm, lot, feed_name):
    """Recalcule le stock d'aliment préparé.
      - lot renseigné : réserve du lot = production du lot − distributions du lot
        (seulement si le lot possède bien une réserve pour ce nom).
      - lot None : stock général ferme = production sans lot − distributions des
        lots SANS réserve propre.
    Un recalcul « lot » rafraîchit aussi la ligne générale (le routage des
    distributions du lot peut avoir changé)."""
    if farm is None:
        return

    if lot is not None:
        lot_id = lot.id if hasattr(lot, 'id') else lot
        has_reserve = FeedPreparation.objects.filter(
            farm=farm, lot_id=lot_id, feed_name=feed_name, status='ACTIVE'
        ).exists()
        if not has_reserve:
            # Plus de réserve pour ce lot → on supprime la ligne (les distributions
            # de ce lot sont routées vers le stock général).
            PreparedFeedInventory.objects.filter(farm=farm, lot_id=lot_id, feed_name=feed_name).delete()
        else:
            produced = FeedPreparation.objects.filter(
                farm=farm, lot_id=lot_id, feed_name=feed_name, status='ACTIVE'
            ).aggregate(Sum('quantity_produced_kg'))['quantity_produced_kg__sum'] or 0
            distributed = Feed.objects.filter(
                lot_id=lot_id, feed_type=feed_name, status='ACTIVE'
            ).aggregate(Sum('quantity_kg'))['quantity_kg__sum'] or 0
            obj, _ = PreparedFeedInventory.objects.get_or_create(farm=farm, lot_id=lot_id, feed_name=feed_name)
            obj.quantity_kg = max(0, float(produced) - float(distributed))
            obj.save()
        # rafraîchir la ligne générale ferme (routage potentiellement modifié)
        recalculate_prepared_feed_inventory(farm, None, feed_name)
        return

    lots_reserved = _lots_with_reserve(farm, feed_name)
    produced = FeedPreparation.objects.filter(
        farm=farm, lot__isnull=True, feed_name=feed_name, status='ACTIVE'
    ).aggregate(Sum('quantity_produced_kg'))['quantity_produced_kg__sum'] or 0
    distributed = Feed.objects.filter(
        lot__farm=farm, feed_type=feed_name, status='ACTIVE'
    ).exclude(lot_id__in=lots_reserved).aggregate(Sum('quantity_kg'))['quantity_kg__sum'] or 0
    existing = PreparedFeedInventory.objects.filter(farm=farm, lot__isnull=True, feed_name=feed_name).first()
    if produced == 0 and distributed == 0:
        # Rien de général pour ce nom : ne pas créer de ligne parasite.
        if existing:
            existing.delete()
        return
    obj = existing or PreparedFeedInventory(farm=farm, lot=None, feed_name=feed_name)
    obj.quantity_kg = max(0, float(produced) - float(distributed))
    obj.save()

def recalculate_health_inventory(farm, product_name):
    """Recalcule le stock de produits de santé — niveau FERME."""
    if farm is None:
        return
    purchase_info = HealthPurchase.objects.filter(
        farm=farm, product_name=product_name, status='ACTIVE'
    ).order_by('-date').first()
    adjusted = _adjustments_total(farm, 'HEALTH', product_name)
    has_adjustments = StockAdjustment.objects.filter(
        farm=farm, item_type='HEALTH', item_name=product_name, status='ACTIVE'
    ).exists()

    if not purchase_info and not has_adjustments:
        # Plus d'achat actif ni d'ajustement. Si aucun soin n'utilise ce nom, la
        # ligne n'a plus de raison d'être (ex. achat renommé) : on la supprime ;
        # sinon stock à 0.
        # (un achat annulé garde sa ligne à 0 ; seul un nom qui n'existe plus
        # dans aucun achat — achat renommé — est supprimé)
        if HealthRecord.objects.filter(lot__farm=farm, product_name=product_name).exists() \
                or HealthPurchase.objects.filter(farm=farm, product_name=product_name).exists():
            HealthInventory.objects.filter(farm=farm, product_name=product_name).update(quantity=0)
        else:
            HealthInventory.objects.filter(farm=farm, product_name=product_name).delete()
        return

    total_purchased = HealthPurchase.objects.filter(
        farm=farm, product_name=product_name, status='ACTIVE'
    ).aggregate(Sum('quantity'))['quantity__sum'] or 0

    total_consumed = HealthRecord.objects.filter(
        lot__farm=farm, product_name=product_name, status='ACTIVE'
    ).aggregate(Sum('quantity'))['quantity__sum'] or 0

    inventory, _ = HealthInventory.objects.get_or_create(farm=farm, product_name=product_name)
    inventory.quantity = max(0, float(total_purchased) - float(total_consumed) + float(adjusted))
    if purchase_info:
        inventory.product_type = purchase_info.product_type
        inventory.unit = purchase_info.unit
    inventory.save()

# --- RÉCEPTEURS (SIGNALS) ---

@receiver(post_save, sender=StockAdjustment)
@receiver(post_delete, sender=StockAdjustment)
def handle_stock_adjustment_change(sender, instance, **kwargs):
    if instance.item_type == 'FEED':
        recalculate_feed_inventory(instance.farm, instance.item_name)
    elif instance.item_type == 'HEALTH':
        recalculate_health_inventory(instance.farm, instance.item_name)

@receiver(post_save, sender=Sale)
@receiver(post_delete, sender=Sale)
def handle_sale_change(sender, instance, **kwargs):
    """
    Synchronise le stock de poules si la vente est de type 'CHICKEN'.
    Gère automatiquement la création/mise à jour du mouvement associé.
    """
    if instance.product_type == 'CHICKEN':
        if instance.status == 'ACTIVE':
            # Créer ou mettre à jour le mouvement associé
            movement_defaults = {
                'lot': instance.lot,
                'type': 'VENTE',
                'quantity': instance.quantity,
                'date': instance.date,
                'reason': f"Vente à {instance.customer_name or 'Client'}. {instance.note or ''}".strip(),
                'status': 'ACTIVE',
                'created_by': instance.created_by
            }

            if hasattr(instance, 'chicken_movement') and instance.chicken_movement:
                # Mise à jour du mouvement existant
                ChickenMovement.objects.filter(id=instance.chicken_movement.id).update(**movement_defaults)
            else:
                # Création d'un nouveau mouvement
                new_move = ChickenMovement.objects.create(**movement_defaults)
                # Lier le mouvement à la vente (via le OneToOneField dans ChickenMovement)
                new_move.sale = instance
                new_move.save()

        elif instance.status == 'ANNULEE':
            # Annuler le mouvement associé si la vente est annulée
            if hasattr(instance, 'chicken_movement') and instance.chicken_movement:
                ChickenMovement.objects.filter(id=instance.chicken_movement.id).update(status='ANNULEE')

        # Recalculer la quantité du lot (déjà fait par le signal du mouvement si un mouvement est créé/modifié)
        # Mais on appelle au cas où pour être sûr de la synchro sale/movement
        recalculate_lot_quantity(instance.lot)

    # Annuler tous les SalePayments associés si la Sale est annulée (applicable à TOUS les types de vente)
    if instance.status == 'ANNULEE':
        from .models import SalePayment
        SalePayment.objects.filter(sale=instance, status='ACTIVE').update(status='ANNULEE')

@receiver(post_save, sender=ChickenMovement)
@receiver(post_delete, sender=ChickenMovement)
def handle_chicken_movement_change(sender, instance, **kwargs):
    recalculate_lot_quantity(instance.lot)

    if kwargs.get('created'):
        alert_type_map = {'MORT': 'MORTALITE', 'MALADE': 'MALADIE', 'GUERI': 'GUERISON', 'AJOUT': 'AJOUT', 'VENTE': 'VENTE'}
        color_map = {'MORT': 'RED', 'MALADE': 'ORANGE', 'GUERI': 'GREEN', 'AJOUT': 'BLUE', 'VENTE': 'PURPLE'}
        _alert, alert_created = HealthAlert.objects.get_or_create(
            movement=instance,
            defaults={
                'farm': instance.lot.farm,
                'lot': instance.lot,
                'type': alert_type_map.get(instance.type),
                'color': color_map.get(instance.type)
            }
        )
        # Notification push + email (mortalité) au propriétaire — APRÈS commit
        # pour ne pas envoyer si la transaction échoue, et sans jamais bloquer
        # l'enregistrement métier.
        if alert_created and instance.type in ('MORT', 'MALADE'):
            def _notify(mv_id=instance.id):
                try:
                    from .models import ChickenMovement
                    from .notifications import notify_health_alert
                    mv = ChickenMovement.objects.select_related('lot__farm__owner').get(id=mv_id)
                    notify_health_alert(mv)
                except Exception:
                    pass
            transaction.on_commit(_notify)
    elif instance.status == 'ANNULEE':
        # Nettoyer l'alerte associée quand le mouvement est annulé
        HealthAlert.objects.filter(movement=instance, is_viewed=False).update(
            is_viewed=True,
            viewed_at=timezone.now()
        )
        
        # P1.7 : Cascade annulation ChickenMovement -> Sale
        # Si ce mouvement est lié à une Sale (type=VENTE), annuler la Sale aussi
        if instance.type == 'VENTE' and instance.sale:
            Sale.objects.filter(id=instance.sale.id).update(status='ANNULEE')

@receiver(pre_save, sender=FeedPurchase)
@receiver(pre_save, sender=HealthPurchase)
def remember_purchase_previous_name(sender, instance, **kwargs):
    """Achat renommé (ex. « Ashley 95% » → « Ashokly 95% ») : on retient l'ancien
    nom pour recalculer AUSSI son stock — sinon une ligne fantôme restait."""
    instance._previous_name = None
    if instance.pk:
        field = 'feed_type' if sender is FeedPurchase else 'product_name'
        instance._previous_name = sender.objects.filter(pk=instance.pk).values_list(field, flat=True).first()


@receiver(post_save, sender=FeedPurchase)
@receiver(post_delete, sender=FeedPurchase)
def handle_feed_purchase_change(sender, instance, **kwargs):
    if instance.farm_id:
        recalculate_feed_inventory(instance.farm, instance.feed_type)
        old = getattr(instance, '_previous_name', None)
        if old and old != instance.feed_type:
            recalculate_feed_inventory(instance.farm, old)

    # Recharger pour avoir le lien expense à jour
    instance.refresh_from_db()

    # Synchronisation Dépense
    try:
        expense = instance.expense
    except Expense.DoesNotExist:
        expense = None

    if instance.status == 'ACTIVE':
        expense_defaults = {
            'farm': instance.farm,
            'lot': instance.lot,
            'category': 'ALIMENTATION',
            'description': f"Achat {instance.feed_type} - {instance.quantity_kg}kg",
            'amount': instance.total_price,
            'date': instance.date,
            'status': 'ACTIVE'
        }
        if expense:
            Expense.objects.filter(id=expense.id).update(**expense_defaults)
        else:
            new_expense = Expense.objects.create(**expense_defaults)
            FeedPurchase.objects.filter(id=instance.id).update(expense=new_expense)
            # Recharger après update pour s'assurer que le lien est persisté
            instance.refresh_from_db()
    elif instance.status == 'ANNULEE' and expense:
        Expense.objects.filter(id=expense.id).update(status='ANNULEE')

    # Analyse des coûts (sans effet Finance) : le prix moyen de la matière a pu
    # changer → mélanges qui l'utilisent, puis leurs distributions.
    if instance.farm_id and kwargs.get('signal') is post_save:
        from .costing import refresh_costs_for_material
        refresh_costs_for_material(instance.farm, instance.feed_type)

@receiver(post_save, sender=HealthPurchase)
@receiver(post_delete, sender=HealthPurchase)
def handle_health_purchase_change(sender, instance, **kwargs):
    if instance.farm_id:
        recalculate_health_inventory(instance.farm, instance.product_name)
        old = getattr(instance, '_previous_name', None)
        if old and old != instance.product_name:
            recalculate_health_inventory(instance.farm, old)

    # Recharger pour avoir le lien expense à jour
    instance.refresh_from_db()

    # Synchronisation Dépense
    try:
        expense = instance.expense
    except Expense.DoesNotExist:
        expense = None

    if instance.status == 'ACTIVE':
        expense_defaults = {
            'farm': instance.farm,
            'category': 'SANTE',
            'description': f"Achat {instance.product_name} - {instance.quantity} {instance.unit}",
            'amount': instance.total_price,
            'date': instance.date,
            'status': 'ACTIVE'
        }
        if expense:
            Expense.objects.filter(id=expense.id).update(**expense_defaults)
        else:
            new_expense = Expense.objects.create(**expense_defaults)
            HealthPurchase.objects.filter(id=instance.id).update(expense=new_expense)
            # Recharger après update pour s'assurer que le lien est persisté
            instance.refresh_from_db()
    elif instance.status == 'ANNULEE' and expense:
        Expense.objects.filter(id=expense.id).update(status='ANNULEE')

@receiver(post_save, sender=Feed)
@receiver(post_delete, sender=Feed)
def handle_feed_usage_change(sender, instance, **kwargs):
    # Distribution rattachée à un lot : on recalcule d'abord la réserve du lot
    # (qui rafraîchit ensuite la ligne générale ferme via le helper).
    farm = instance.lot.farm if instance.lot_id else None
    recalculate_prepared_feed_inventory(farm, instance.lot, instance.feed_type)
    # Coût de la distribution (analyse) : kg × coût moyen au kg du mélange.
    if kwargs.get('signal') is post_save and instance.lot_id:
        from .costing import compute_feed_cost
        compute_feed_cost(instance)

@receiver(post_save, sender=FeedPreparation)
@receiver(post_delete, sender=FeedPreparation)
def handle_feed_preparation_change(sender, instance, **kwargs):
    recalculate_prepared_feed_inventory(instance.farm, instance.lot, instance.feed_name)
    # Recalculate all affected raw materials (niveau ferme)
    materials = instance.ingredients.values_list('material_name', flat=True).distinct()
    for mat in materials:
        recalculate_feed_inventory(instance.farm, mat)
    # Un mélange ajouté/annulé change le coût moyen de l'aliment préparé.
    from .costing import refresh_feed_costs
    refresh_feed_costs(instance.farm, instance.feed_name)


@receiver(post_save, sender=FeedPreparationIngredient)
@receiver(post_delete, sender=FeedPreparationIngredient)
def handle_feed_preparation_ingredient_change(sender, instance, **kwargs):
    recalculate_feed_inventory(instance.preparation.farm, instance.material_name)
    # Coût du mélange (analyse) : juste quel que soit le chemin d'écriture
    # (formulaire, synchro, admin…), puis ses distributions.
    from .costing import compute_preparation_cost, refresh_feed_costs
    prep = FeedPreparation.objects.filter(id=instance.preparation_id).select_related('farm').first()
    if prep is not None:
        compute_preparation_cost(prep)
        refresh_feed_costs(prep.farm, prep.feed_name)

@receiver(post_save, sender=HealthRecord)
@receiver(post_delete, sender=HealthRecord)
def handle_health_usage_change(sender, instance, **kwargs):
    farm = instance.lot.farm if instance.lot_id else None
    recalculate_health_inventory(farm, instance.product_name)

@receiver(post_save, sender=Payroll)
@receiver(post_delete, sender=Payroll)
def handle_payroll_change(sender, instance, **kwargs):
    try:
        if not instance.employee_id or not instance.employee:
            return
    except Exception:
        return

    # Recharger pour avoir le lien expense à jour
    instance.refresh_from_db()

    if instance.status == 'ACTIVE':
        expense_defaults = {
            'farm': instance.employee.farm,
            'category': 'SALAIRE',
            'description': f"Salaire {instance.date.strftime('%B %Y')} - {instance.employee.user.name}",
            'amount': instance.amount_paid,
            'date': instance.date,
            'status': 'ACTIVE'
        }
        if instance.expense:
            Expense.objects.filter(id=instance.expense.id).update(**expense_defaults)
        else:
            new_expense = Expense.objects.create(**expense_defaults)
            Payroll.objects.filter(id=instance.id).update(expense=new_expense)
            # Recharger après update pour s'assurer que le lien est persisté
            instance.refresh_from_db()
    elif instance.status == 'ANNULEE' and instance.expense:
        Expense.objects.filter(id=instance.expense.id).update(status='ANNULEE')

@receiver(post_save, sender=Bonus)
def handle_bonus_change(sender, instance, created, **kwargs):
    """Synchronise une dépense quand une prime est créée ou annulée."""
    if instance.status == 'ACTIVE':
        expense_defaults = {
            'farm': instance.employee.farm,
            'category': 'PRIME',
            'description': f"Prime {instance.get_bonus_type_display()} - {instance.employee.user.name}",
            'amount': instance.amount,
            'date': instance.date,
            'status': 'ACTIVE'
        }
        if instance.expense:
            # Mise à jour si l'Expense existe déjà
            Expense.objects.filter(id=instance.expense.id).update(**expense_defaults)
        else:
            # Création d'une nouvelle Expense
            new_expense = Expense.objects.create(**expense_defaults)
            Bonus.objects.filter(id=instance.id).update(expense=new_expense)
            instance.refresh_from_db()
    elif instance.status == 'ANNULEE' and instance.expense:
        # Annuler l'Expense lié directement via OneToOne
        Expense.objects.filter(id=instance.expense.id).update(status='ANNULEE')


@receiver(post_save, sender=Employee)
def sync_user_active_status(sender, instance, **kwargs):
    user = instance.user
    is_active = (instance.status == 'ACTIF')
    if user.is_active != is_active:
        user.is_active = is_active
        user.save(update_fields=['is_active'])

@receiver(post_save, sender=Lot)
def handle_lot_status_change(sender, instance, **kwargs):
    """
    Automate actions when a Lot status changes.
    - If status becomes TERMINE or ARCHIVE, deactivate all associated reminders.
    """
    if instance.status in ['TERMINE', 'ARCHIVE']:
        # Deactivate reminders associated with this lot
        Reminder.objects.filter(lot=instance, status='PENDING').update(status='INACTIVE')


@receiver(pre_save, sender=Reminder)
def reset_reminder_push_flag(sender, instance, **kwargs):
    """Réarme la notification « rappel dû » quand l'échéance est repoussée
    (ex. rappel répétitif dont on programme la prochaine occurrence) ou quand
    le rappel repasse en attente."""
    if not instance.pk:
        return
    try:
        prev = sender.objects.get(pk=instance.pk)
    except sender.DoesNotExist:
        return
    if instance.date != prev.date or instance.time != prev.time or \
       (instance.status == 'PENDING' and prev.status != 'PENDING'):
        instance.push_sent = False
