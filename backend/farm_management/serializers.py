from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
import re
from rest_framework import serializers
from django.db.models import Sum
from .models import (
    User, Farm, FarmUser, Lot, Production, Sale, SalePayment, Feed, HealthRecord,
    ChickenMovement, Employee, Expense, Reminder, Payroll, Attendance,
    Task, ActivityLog, FeedInventory, HealthInventory, FeedPurchase,
    HealthPurchase, HealthAlert, FeedPreparation, FeedPreparationIngredient,
    PreparedFeedInventory, Bonus, EmployeeRequest, LotExpense, EggConversion,
    ContactMessage, StockAdjustment, FeedPlan, RecurringCharge, ProductionPlan,
    compute_period_key, compute_period_label
)

# --- FONCTIONS DE VALIDATION CHRONOLOGIQUE ---

def validate_health_integrity(lot, exclude_id=None, mock_movement=None):
    movements = list(lot.movements.filter(status='ACTIVE').order_by('date', 'id'))
    if exclude_id: movements = [m for m in movements if m.id != exclude_id]
    if mock_movement: movements.append(mock_movement)
    movements.sort(key=lambda x: (x.date, x.id if hasattr(x, 'id') and x.id else float('inf')))

    sick_count = 0
    for m in movements:
        if m.type == 'MALADE': sick_count += m.quantity
        elif m.type == 'GUERI': sick_count -= m.quantity
        if sick_count < 0: return False, f"Le {m.date.strftime('%d/%m/%Y')}, impossible d'enregistrer cette guérison : le nombre de sujets guéris dépasserait le nombre de malades (écart : {abs(sick_count)})."
    return True, None

def validate_bird_stock_integrity(lot, exclude_id=None, mock_movement=None):
    movements = list(lot.movements.filter(status='ACTIVE').order_by('date', 'id'))
    if exclude_id: movements = [m for m in movements if m.id != exclude_id]
    if mock_movement: movements.append(mock_movement)
    movements.sort(key=lambda x: (x.date, x.id if hasattr(x, 'id') and x.id else float('inf')))

    count = lot.initial_quantity
    for m in movements:
        if m.type == 'AJOUT': count += m.quantity
        elif m.type in ['MORT', 'VENTE']: count -= m.quantity
        if count < 0: return False, f"Le {m.date.strftime('%d/%m/%Y')}, opération impossible : le stock de poules deviendrait négatif à cette date."
    return True, None

def validate_egg_stock_integrity(lot, product_type, exclude_id=None, mock_item=None, is_prod=True):
    prods = list(lot.productions.filter(status='ACTIVE').order_by('date', 'id'))
    sales = list(lot.sales.filter(status='ACTIVE', product_type=product_type).order_by('date', 'id'))
    # EggConversions augmentent le stock vendable (to_state='VENDABLE')
    conversions = list(lot.egg_conversions.filter(status='ACTIVE', to_state='VENDABLE').order_by('conversion_date', 'id'))
    if exclude_id:
        if is_prod: prods = [p for p in prods if p.id != exclude_id]
        else: sales = [s for s in sales if s.id != exclude_id]
    if mock_item:
        if is_prod: prods.append(mock_item)
        else: sales.append(mock_item)
    items = []
    for p in prods:
        qty = p.casiers_vendables if product_type == 'NORMAL' else (p.oeufs_casses / 30.0)
        items.append({'date': p.date, 'type': 'PROD', 'qty': qty, 'id': getattr(p, 'id', 0)})
    for c in conversions:
        # Une conversion ajoute des casiers vendables
        if product_type == 'NORMAL':
            items.append({'date': c.conversion_date, 'type': 'CONV', 'qty': float(c.quantity), 'id': c.id})
    for s in sales:
        items.append({'date': s.date, 'type': 'SALE', 'qty': float(s.quantity), 'id': getattr(s, 'id', 0)})
    items.sort(key=lambda x: (x['date'], 0 if x['type'] == 'PROD' else 1 if x['type'] == 'CONV' else 2, x['id'] or float('inf')))
    stock = 0.0
    for it in items:
        if it['type'] in ('PROD', 'CONV'): stock += it['qty']
        else: stock -= it['qty']
        if stock < -0.01:
            label = "normaux" if product_type == 'NORMAL' else "cassés"
            return False, f"Le {it['date'].strftime('%d/%m/%Y')}, stock de casiers {label} insuffisant pour valider cette opération."
    return True, None

def _first_new_shortage(baseline, proposed):
    """Compare deux historiques triés [{'date','qty','type','key'}] (IN/OUT).

    Renvoie le premier événement de `proposed` où le stock cumulé passe sous 0
    ET devient pire qu'avant la modification (`baseline` au même instant), ou
    None. Ainsi un historique déjà incohérent (p. ex. des mélanges datés avant
    les achats de leurs ingrédients) ne bloque plus les opérations qui n'y sont
    pour rien — un achat, qui ne fait qu'ajouter du stock, passe toujours —
    tandis qu'une opération qui crée ou aggrave un manque reste refusée."""
    from bisect import bisect_right
    keys, cumul, stock = [], [], 0.0
    for it in baseline:
        stock += it['qty'] if it['type'] == 'IN' else -it['qty']
        keys.append(it['key'])
        cumul.append(stock)
    stock = 0.0
    for it in proposed:
        stock += it['qty'] if it['type'] == 'IN' else -it['qty']
        if stock < -0.01:
            i = bisect_right(keys, it['key'])
            before = cumul[i - 1] if i else 0.0
            if stock < min(0.0, before) - 0.01:
                return it, stock
    return None


def _timeline(ins, outs, in_qty, out_qty):
    """Historique trié (date, entrées avant sorties, id) pour `_first_new_shortage`."""
    combined = []
    for p in ins:
        combined.append({'date': p.date, 'qty': float(in_qty(p)), 'type': 'IN', 'id': getattr(p, 'id', 0)})
    for u in outs:
        combined.append({'date': u.date, 'qty': float(out_qty(u)), 'type': 'OUT', 'id': getattr(u, 'id', 0)})
    for it in combined:
        it['key'] = (it['date'], 0 if it['type'] == 'IN' else 1, it['id'] or float('inf'))
    combined.sort(key=lambda x: x['key'])
    return combined


class _MockUsage:
    """Petit objet-usage synthétique pour les balayages chronologiques."""
    def __init__(self, date, qty, _id=0):
        self.date = date
        self.quantity_kg = qty
        self.quantity = qty
        self.id = _id


def _adjustment_moves(farm, item_type, name, skip_id=None):
    """Ajustements de stock ACTIFS → (entrées, sorties) pour les balayages
    chronologiques. Id 0 : jamais confondus avec l'`exclude_id` d'un achat/usage."""
    ins, outs = [], []
    for a in StockAdjustment.objects.filter(farm=farm, item_type=item_type, item_name=name, status='ACTIVE'):
        if skip_id and a.id == skip_id:
            continue
        q = float(a.quantity_delta)
        if q > 0:
            ins.append(_MockUsage(a.date, q))
        elif q < 0:
            outs.append(_MockUsage(a.date, -q))
    return ins, outs


def _base_moves(farm, item_type, name):
    """Achats (entrées) et consommations (sorties) d'un article, hors ajustements."""
    if item_type == 'FEED':
        purchases = list(FeedPurchase.objects.filter(farm=farm, feed_type=name, status='ACTIVE'))
        usages = [
            _MockUsage(pi.preparation.date, float(pi.quantity_used_kg), pi.id)
            for pi in FeedPreparationIngredient.objects.filter(
                preparation__farm=farm, material_name=name, preparation__status='ACTIVE'
            ).select_related('preparation')
        ]
    else:
        purchases = list(HealthPurchase.objects.filter(farm=farm, product_name=name, status='ACTIVE'))
        usages = list(HealthRecord.objects.filter(lot__farm=farm, product_name=name, status='ACTIVE'))
    return purchases, usages


def validate_stock_adjustment(farm, item_type, name, date=None, delta=None, skip_id=None):
    """Un ajustement (nouveau `date`/`delta`, ou annulation de `skip_id`) ne doit
    pas créer ni aggraver un manque dans l'historique du stock."""
    if farm is None:
        return True, None
    qty = (lambda x: x.quantity_kg) if item_type == 'FEED' else (lambda x: x.quantity)
    purchases, usages = _base_moves(farm, item_type, name)
    all_in, all_out = _adjustment_moves(farm, item_type, name)
    baseline = _timeline(purchases + all_in, usages + all_out, qty, qty)
    kept_in, kept_out = _adjustment_moves(farm, item_type, name, skip_id=skip_id)
    if delta is not None and date is not None and float(delta) != 0:
        if float(delta) > 0:
            kept_in = kept_in + [_MockUsage(date, float(delta))]
        else:
            kept_out = kept_out + [_MockUsage(date, -float(delta))]
    proposed = _timeline(purchases + kept_in, usages + kept_out, qty, qty)
    found = _first_new_shortage(baseline, proposed)
    if found:
        it, stock = found
        unite = 'kg' if item_type == 'FEED' else 'unités'
        if item_type == 'HEALTH':
            inv = HealthInventory.objects.filter(farm=farm, product_name=name).first()
            if inv:
                unite = inv.unit
        return False, (f"Le {it['date'].strftime('%d/%m/%Y')}, le stock de '{name}' deviendrait négatif "
                       f"({stock + it['qty']:.1f} {unite} disponibles, {it['qty']:.1f} retirés).")
    return True, None


def _farm_of(obj):
    """Résout la ferme depuis un lot, une ferme, ou un objet exposant .farm."""
    if obj is None:
        return None
    from .models import Farm, Lot
    if isinstance(obj, Farm):
        return obj
    if isinstance(obj, Lot):
        return obj.farm
    return getattr(obj, 'farm', None)


def validate_inventory_integrity(farm_or_lot, item_type, name, exclude_id=None, mock_item=None, is_purchase=True, lot=None):
    """Validation chronologique du stock — niveau FERME.

    `farm_or_lot` : une Farm (ou un Lot, dont on déduit la ferme — rétro-compat).
    `lot` : pour l'aliment préparé uniquement, restreint à la réserve du lot.
    """
    from .models import PreparedFeedInventory
    farm = _farm_of(farm_or_lot)
    if farm is None:
        return True, None

    if item_type == 'FEED':
        # Aliment préparé ? (présent dans le stock préparé de la ferme)
        prepared_qs = PreparedFeedInventory.objects.filter(farm=farm, feed_name=name)
        if lot is not None:
            prepared_qs = prepared_qs.filter(lot=lot)
        prepared_inventory = prepared_qs.first()
        if prepared_inventory:
            if mock_item and not is_purchase:
                # Distribution d'aliment préparé : contrôle CHRONOLOGIQUE complet
                # (production des mélanges vs distributions, triées par date). Ceci
                # crédite correctement la ligne éditée via `exclude_id` — sinon un
                # simple changement de date sur une distribution existante était
                # rejeté à tort (« stock insuffisant ») parce qu'on comparait au
                # stock instantané sans re-créditer cette même ligne.
                return validate_prepared_feed_integrity(
                    farm, name, exclude_id=exclude_id, mock_item=mock_item, is_prod=False, lot=lot
                )
            return True, None

        # Matière première : achats de la ferme − consommation dans ses mélanges
        purchases = list(FeedPurchase.objects.filter(farm=farm, feed_type=name, status='ACTIVE').order_by('date', 'id'))
        prep_ings = FeedPreparationIngredient.objects.filter(
            preparation__farm=farm, material_name=name, preparation__status='ACTIVE'
        ).select_related('preparation')
        usages = [_MockUsage(pi.preparation.date, float(pi.quantity_used_kg), pi.id) for pi in prep_ings]
    else:
        purchases = list(HealthPurchase.objects.filter(farm=farm, product_name=name, status='ACTIVE').order_by('date', 'id'))
        usages = list(HealthRecord.objects.filter(lot__farm=farm, product_name=name, status='ACTIVE').order_by('date', 'id'))

    adj_in, adj_out = _adjustment_moves(farm, item_type, name)
    return _chronological_stock_sweep(farm, item_type, name, purchases + adj_in, usages + adj_out, exclude_id, mock_item, is_purchase)


def validate_raw_material_integrity(farm, material_name, exclude_id=None, mock_item=None, is_purchase=True):
    """Contrôle chronologique dédié aux MATIÈRES PREMIÈRES (feed_type des achats /
    ingrédients de mélange), sans passer par l'aiguillage « aliment préparé » de
    `validate_inventory_integrity` — qui interpréterait à tort une matière première
    dont le nom coïnciderait avec un mélange existant comme une distribution
    d'aliment préparé. Utilisé pour les ACHATS de matière première (is_purchase=True)
    et pour la consommation d'un INGRÉDIENT de mélange (is_purchase=False)."""
    if farm is None:
        return True, None
    purchases = list(FeedPurchase.objects.filter(farm=farm, feed_type=material_name, status='ACTIVE').order_by('date', 'id'))
    prep_ings = FeedPreparationIngredient.objects.filter(
        preparation__farm=farm, material_name=material_name, preparation__status='ACTIVE'
    ).select_related('preparation')
    usages = [_MockUsage(pi.preparation.date, float(pi.quantity_used_kg), pi.id) for pi in prep_ings]
    adj_in, adj_out = _adjustment_moves(farm, 'FEED', material_name)
    return _chronological_stock_sweep(farm, 'FEED', material_name, purchases + adj_in, usages + adj_out, exclude_id, mock_item, is_purchase)


def _chronological_stock_sweep(farm, item_type, name, purchases, usages, exclude_id, mock_item, is_purchase):
    """Balayage chronologique commun achats(IN)/consommation(OUT), triés par date
    puis IN-avant-OUT puis id. Rejette si la modification fait passer le stock
    cumulé sous 0 là où il ne l'était pas déjà (voir `_first_new_shortage`)."""
    qty = (lambda x: x.quantity_kg) if item_type == 'FEED' else (lambda x: x.quantity)
    baseline = _timeline(purchases, usages, qty, qty)
    if exclude_id:
        if is_purchase: purchases = [p for p in purchases if p.id != exclude_id]
        else: usages = [u for u in usages if u.id != exclude_id]
    if mock_item:
        if is_purchase: purchases = purchases + [mock_item]
        else: usages = usages + [mock_item]
    proposed = _timeline(purchases, usages, qty, qty)

    found = _first_new_shortage(baseline, proposed)
    if found:
        it, stock = found
        if item_type == 'FEED':
            unite = "kg"
        else:
            unite = "unités"
            try:
                inv = HealthInventory.objects.filter(farm=farm, product_name=name).first()
                if inv: unite = inv.unit
            except: pass
        return False, f"Le {it['date'].strftime('%d/%m/%Y')}, stock de '{name}' insuffisant ({stock + it['qty']:.1f} {unite} disponibles, {it['qty']:.1f} requis)."
    return True, None

def validate_prepared_feed_integrity(farm_or_lot, feed_name, exclude_id=None, mock_item=None, is_prod=True, lot=None):
    """Validation chronologique pour l'aliment préparé.

    `lot` renseigné → réserve du lot (production du lot vs distributions du lot).
    `lot` None      → stock général ferme (production sans lot vs distributions
    des lots sans réserve propre)."""
    farm = _farm_of(farm_or_lot)
    if farm is None:
        return True, None

    prep_qs = FeedPreparation.objects.filter(farm=farm, feed_name=feed_name, status='ACTIVE')
    if lot is not None:
        prods = list(prep_qs.filter(lot=lot).order_by('date', 'id'))
        distributions = list(Feed.objects.filter(lot=lot, feed_type=feed_name, status='ACTIVE').order_by('date', 'id'))
    else:
        prods = list(prep_qs.filter(lot__isnull=True).order_by('date', 'id'))
        reserved_lot_ids = list(prep_qs.filter(lot__isnull=False).values_list('lot_id', flat=True).distinct())
        distributions = list(
            Feed.objects.filter(lot__farm=farm, feed_type=feed_name, status='ACTIVE')
            .exclude(lot_id__in=reserved_lot_ids).order_by('date', 'id')
        )

    baseline = _timeline(prods, distributions, lambda p: p.quantity_produced_kg, lambda d: d.quantity_kg)
    if exclude_id:
        if is_prod: prods = [p for p in prods if p.id != exclude_id]
        else: distributions = [d for d in distributions if d.id != exclude_id]
    if mock_item:
        if is_prod: prods = prods + [mock_item]
        else: distributions = distributions + [mock_item]
    proposed = _timeline(prods, distributions, lambda p: p.quantity_produced_kg, lambda d: d.quantity_kg)

    found = _first_new_shortage(baseline, proposed)
    if found:
        it, stock = found
        return False, f"Le {it['date'].strftime('%d/%m/%Y')}, stock de '{feed_name}' insuffisant ({stock + it['qty']:.1f} kg disponibles, {it['qty']:.1f} requis)."
    return True, None

# --- SERIALIZERS ---

class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    def validate(self, attrs):
        email = attrs.get('email') or attrs.get('username')
        password = attrs.get('password')
        
        # Vérifier d'abord si l'utilisateur existe et s'il est inactif
        if email:
            from django.contrib.auth import get_user_model
            User = get_user_model()
            user = User.objects.filter(email=email).first()
            if user and user.check_password(password):
                if user.is_superuser:
                    # Obfuscation pour le SuperAdmin
                    raise serializers.ValidationError({"detail": "Email ou mot de passe incorrect."})
                if not user.is_active:
                    raise serializers.ValidationError({"detail": "Ce compte est désactivé. Veuillez contacter l'administrateur."})

        try:
            data = super().validate(attrs)
            return data
        except Exception:
            raise serializers.ValidationError({"detail": "Email ou mot de passe incorrect."})

class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id', 'name', 'email', 'phone', 'address', 'profile_image', 'role', 'created_at', 'updated_at', 'password', 'is_superuser']
        extra_kwargs = {'password': {'write_only': True}}
        read_only_fields = ['is_superuser', 'is_staff']

    def validate_role(self, value):
        user = self.context.get('request').user
        if user and user.is_authenticated and user.role != 'PROPRIETAIRE':
            # Si l'utilisateur n'est pas propriétaire, il ne peut pas changer de rôle
            # Sauf lors de la création initiale si AllowAny est utilisé (mais ici create_user gère le défaut)
            if self.instance and self.instance.role != value:
                raise serializers.ValidationError("Seul un propriétaire peut modifier les rôles.")
        return value

    def validate_password(self, value):
        from .password_utils import validate_password_strength
        return validate_password_strength(value, user=self.instance)

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)

    def update(self, instance, validated_data):
        # DRF's default ModelSerializer.update() fait un simple `setattr` sur
        # chaque champ, ce qui écrirait le mot de passe EN CLAIR dans la base
        # (`instance.password = "..."`) au lieu de le hasher. Cela cassait
        # aussi la connexion : la valeur stockée n'étant plus un hash Django
        # valide, `check_password()` échoue systématiquement ensuite.
        # On sort donc le mot de passe du lot commun pour le hasher via
        # `set_password()`, quel que soit l'appelant (le propriétaire modifiant
        # un employé, un utilisateur modifiant son propre profil, etc.).
        password = validated_data.pop('password', None)
        instance = super().update(instance, validated_data)
        if password:
            instance.set_password(password)
            instance.save(update_fields=['password'])
        return instance

class FarmSerializer(serializers.ModelSerializer):
    has_data = serializers.SerializerMethodField()

    class Meta:
        model = Farm
        fields = '__all__'
        read_only_fields = ['owner']

    def validate(self, data):
        capacity = data.get('capacity', getattr(self.instance, 'capacity', None))
        if capacity is None:
            return data

        try:
            capacity = int(capacity)
        except (TypeError, ValueError):
            return data

        if capacity < 0:
            raise serializers.ValidationError({"capacity": "La capacité d'une ferme ne peut pas être négative."})

        farm = self.instance
        if farm is not None and capacity > 0:
            current_occupancy = farm.lots.filter(status='ACTIF').aggregate(total=Sum('current_quantity'))['total'] or 0
            if current_occupancy > capacity:
                raise serializers.ValidationError({
                    "capacity": f"La capacité de la ferme ne peut pas être inférieure à son occupation actuelle ({current_occupancy} poules)."
                })

        return data

    def get_has_data(self, obj):
        return (
            obj.lots.exists() or
            obj.expenses.exists() or
            obj.feed_purchases.exists() or
            obj.health_purchases.exists() or
            obj.activity_logs.exists() or
            obj.employees.exists()
        )

class FarmUserSerializer(serializers.ModelSerializer):
    user_name = serializers.ReadOnlyField(source='user.name')
    user_email = serializers.ReadOnlyField(source='user.email')
    class Meta:
        model = FarmUser
        fields = '__all__'

class LotExpenseSerializer(serializers.ModelSerializer):
    class Meta:
        model = LotExpense
        fields = '__all__'

class LotSerializer(serializers.ModelSerializer):
    lot_expenses = LotExpenseSerializer(many=True, read_only=True)
    current_eggs_stock = serializers.SerializerMethodField()
    current_broken_eggs_stock = serializers.SerializerMethodField()
    total_casiers_produits = serializers.SerializerMethodField()
    has_data = serializers.SerializerMethodField()

    class Meta:
        model = Lot
        fields = [
            'id', 'farm', 'name', 'breed', 'initial_quantity',
            'current_quantity', 'purchase_date', 'purchase_price',
            'unit_price', 'subjects_price', 'extra_expenses', 'real_cost_per_subject',
            'supplier', 'status', 'motif_fin', 'created_at', 'updated_at',
            'current_eggs_stock', 'current_broken_eggs_stock', 'total_casiers_produits',
            'has_data', 'lot_expenses'
        ]
        # Calculé par Lot.save() (coût total / quantité initiale). L'app l'envoie
        # aussi, NON arrondi (ex. 47 000 000 / 2 086 = 22531.1601…) → « no more
        # than 10 digits » et la création du lot était refusée. Valeur client ignorée.
        read_only_fields = ['real_cost_per_subject']

    def validate(self, data):
        farm = data.get('farm', self.instance.farm if self.instance else None)
        if farm:
            capacity = getattr(farm, 'capacity', 0) or 0
            if capacity > 0:
                initial_quantity = data.get('initial_quantity', self.instance.initial_quantity if self.instance else None)
                current_quantity = data.get('current_quantity', self.instance.current_quantity if self.instance else None)

                if initial_quantity is None and self.instance is None:
                    initial_quantity = 0
                if current_quantity is None and self.instance is None:
                    current_quantity = 0

                # Quantité proposée pour CE lot (initial_quantity pour création, current_quantity sinon)
                proposed_quantity = max(int(initial_quantity or 0), int(current_quantity or 0))

                # 🔧 SOMME de tous les lots ACTIFS de la ferme (exclure le lot en cours d'édition)
                from .models import Lot
                existing_lots = Lot.objects.filter(farm=farm, status='ACTIF')
                if self.instance:
                    existing_lots = existing_lots.exclude(id=self.instance.id)
                existing_total = existing_lots.aggregate(Sum('current_quantity'))['current_quantity__sum'] or 0

                # Quantité actuelle du lot en cours d'édition (si modification)
                current_instance_qty = self.instance.current_quantity if self.instance else 0

                # Pour une création : total = somme des lots existants + proposed_quantity
                # Pour une modification : total = somme des lots existants + proposed_quantity (le current_qty du lot édité est remplacé)
                total_with_new_lot = existing_total + proposed_quantity

                if total_with_new_lot > capacity:
                    raise serializers.ValidationError(
                        f"Capacité de la ferme dépassée : {existing_total} poules existantes"
                        f" + {proposed_quantity} = {total_with_new_lot} > capacité {capacity}."
                    )

                # Validation supplémentaire : le lot individuel ne peut pas dépasser la capacité non plus
                if proposed_quantity > capacity:
                    raise serializers.ValidationError(
                        f"La quantité du lot ({proposed_quantity}) ne peut pas dépasser la capacité de la ferme ({capacity})."
                    )
        return data

    def get_has_data(self, obj):
        return (
            obj.productions.exists() or
            obj.sales.exists() or
            obj.feeds.exists() or
            obj.health_records.exists() or
            obj.movements.exists() or
            obj.feed_purchases.exists() or
            obj.health_purchases.exists() or
            obj.reminders.exists() or
            obj.tasks.exists() or
            obj.attendances.exists() or
            obj.activity_logs.exists()
        )

    def get_current_eggs_stock(self, obj):
        prods = obj.productions.filter(status='ACTIVE').aggregate(Sum('casiers_vendables'))['casiers_vendables__sum'] or 0
        sales = obj.sales.filter(status='ACTIVE', product_type='NORMAL').aggregate(Sum('quantity'))['quantity__sum'] or 0
        conversions = obj.egg_conversions.filter(status='ACTIVE', to_state='VENDABLE').aggregate(Sum('quantity'))['quantity__sum'] or 0
        return (prods + conversions) - sales

    def get_current_broken_eggs_stock(self, obj):
        # Somme des œufs cassés (unités) convertie en casiers (30 œufs/casier)
        total_broken_eggs = obj.productions.filter(status='ACTIVE').aggregate(Sum('oeufs_casses'))['oeufs_casses__sum'] or 0
        sales = obj.sales.filter(status='ACTIVE', product_type='BROKEN').aggregate(Sum('quantity'))['quantity__sum'] or 0
        return round((total_broken_eggs / 30.0) - float(sales), 2)

    def get_total_casiers_produits(self, obj):
        return obj.productions.filter(status='ACTIVE').aggregate(Sum('casiers_produits'))['casiers_produits__sum'] or 0

class ProductionSerializer(serializers.ModelSerializer):
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    en_attente_actuel = serializers.SerializerMethodField()
    vendables_actuels = serializers.SerializerMethodField()
    conversions = serializers.SerializerMethodField()

    class Meta:
        model = Production
        fields = '__all__'
        read_only_fields = ['created_by']

    def get_en_attente_actuel(self, obj):
        if obj.status == 'ANNULEE':
            return 0
        conversions_sum = obj.conversions.filter(status='ACTIVE').aggregate(Sum('quantity'))['quantity__sum'] or 0
        return max(0, obj.casiers_produits - obj.casiers_vendables - conversions_sum)

    def get_vendables_actuels(self, obj):
        if obj.status == 'ANNULEE':
            return 0
        conversions_sum = obj.conversions.filter(status='ACTIVE').aggregate(Sum('quantity'))['quantity__sum'] or 0
        return obj.casiers_vendables + conversions_sum

    def get_conversions(self, obj):
        convs = obj.conversions.filter(status='ACTIVE').order_by('-conversion_date')
        return EggConversionSerializer(convs, many=True).data

    def validate(self, data):
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot and lot.status == 'ARCHIVE':
            raise serializers.ValidationError("Ce lot est archivé. Réactivez-le pour effectuer des modifications.")
        if lot and lot.status == 'TERMINE':
            raise serializers.ValidationError("Ce lot est terminé. Réactivez-le pour effectuer des modifications.")

        # Validation métier : casiers_vendables ne peut pas dépasser casiers_produits
        casiers_produits = data.get('casiers_produits', self.instance.casiers_produits if self.instance else 0)
        casiers_vendables = data.get('casiers_vendables', self.instance.casiers_vendables if self.instance else 0)
        if casiers_vendables > casiers_produits:
            raise serializers.ValidationError(
                f"Les casiers vendables ({casiers_vendables}) ne peuvent pas dépasser les casiers produits ({casiers_produits})."
            )

        if lot and data.get('status', self.instance.status if self.instance else 'ACTIVE') == 'ACTIVE':
            mock = Production(date=data.get('date', self.instance.date if self.instance else None), casiers_produits=casiers_produits, casiers_vendables=casiers_vendables, oeufs_casses=data.get('oeufs_casses', self.instance.oeufs_casses if self.instance else 0))
            for pt in ['NORMAL', 'BROKEN']:
                ok, err = validate_egg_stock_integrity(lot, pt, exclude_id=getattr(self.instance, 'id', None), mock_item=mock)
                if not ok: raise serializers.ValidationError(err)
        return data

class EggConversionSerializer(serializers.ModelSerializer):
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    lot = serializers.PrimaryKeyRelatedField(queryset=Lot.objects.all(), required=False)
    farm = serializers.PrimaryKeyRelatedField(queryset=Farm.objects.all(), required=False)
    class Meta:
        model = EggConversion
        fields = '__all__'
        read_only_fields = ['created_by', 'created_at', 'updated_at']

    def validate(self, data):
        production = data.get('production', self.instance.production if self.instance else None)
        if not production:
            raise serializers.ValidationError("La production est requise.")

        lot = data.get('lot', self.instance.lot if self.instance else None)
        if not lot:
            lot = production.lot
            data['lot'] = lot

        farm = data.get('farm', self.instance.farm if self.instance else None)
        if not farm:
            farm = lot.farm
            data['farm'] = farm

        if lot and lot.status == 'ARCHIVE':
            raise serializers.ValidationError("Ce lot est archivé. Réactivez-le pour effectuer des modifications.")
        if lot and lot.status == 'TERMINE':
            raise serializers.ValidationError("Ce lot est terminé. Réactivez-le pour effectuer des modifications.")

        if production.status == 'ANNULEE':
            raise serializers.ValidationError("Cette production est annulée. Impossible d'effectuer des conversions.")

        quantity = data.get('quantity', 0)
        if quantity is None or quantity <= 0:
            raise serializers.ValidationError("La quantité doit être un nombre entier positif.")
        if not isinstance(quantity, int):
            try:
                quantity = int(quantity)
            except (ValueError, TypeError):
                raise serializers.ValidationError("La quantité doit être un nombre entier.")
        if quantity <= 0:
            raise serializers.ValidationError("La quantité doit être supérieure à zéro.")

        # Vérifier le stock en attente disponible
        already_converted = EggConversion.objects.filter(
            production=production, status='ACTIVE'
        ).exclude(id=getattr(self.instance, 'id', None)).aggregate(Sum('quantity'))['quantity__sum'] or 0
        en_attente = production.casiers_produits - production.casiers_vendables - already_converted
        if quantity > en_attente:
            raise serializers.ValidationError(
                f"Quantité insuffisante en attente. Disponible : {en_attente} casier(s)."
            )

        # Vérification chronologique du stock d'œufs
        if lot and data.get('status', self.instance.status if self.instance else 'ACTIVE') == 'ACTIVE':
            from datetime import date
            conv_date = data.get('conversion_date', self.instance.conversion_date if self.instance else date.today())
            ok, err = validate_egg_stock_integrity(lot, 'NORMAL', exclude_id=None, mock_item=None, is_prod=True)
            if not ok:
                raise serializers.ValidationError(err)

        return data

class SalePaymentSerializer(serializers.ModelSerializer):
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    class Meta:
        model = SalePayment
        fields = '__all__'
        read_only_fields = ['created_by']
        # lot/farm sont dérivés de la vente dans SalePaymentViewSet.perform_create
        # quand ils ne sont pas fournis par le client — ne pas les exiger ici.
        extra_kwargs = {
            'lot': {'required': False},
            'farm': {'required': False},
        }

    def validate(self, data):
        """
        🔒 Règle métier encaissement (créance) :
          1. Montant strictement positif.
          2. On ne peut pas encaisser sur une vente annulée.
          3. La somme des paiements ACTIFS (hors celui modifié) + ce montant
             ne doit PAS dépasser le montant total de la vente.
        Cette règle s'applique à la source de vérité (MySQL) et garantit que
        le montant encaissé ne dépasse jamais la créance restante (#7/#8).
        """
        from django.db.models import Sum

        sale = data.get('sale') or (self.instance.sale if self.instance else None)
        if sale is None:
            return data

        amount = data.get('amount')
        if amount is None and self.instance is not None:
            amount = self.instance.amount
        if amount is not None and float(amount) <= 0:
            raise serializers.ValidationError("Le montant encaissé doit être supérieur à zéro.")
        if amount is None:
            return data

        if sale.status == 'ANNULEE':
            raise serializers.ValidationError(
                "Cette vente est annulée. Impossible d'enregistrer un paiement."
            )

        total_amount = float(sale.total_amount)
        already_paid = float(
            sale.payments.filter(status='ACTIVE').aggregate(t=Sum('amount'))['t'] or 0
        )
        # En édition, ne pas compter le paiement en cours de modification.
        if self.instance is not None and self.instance.status == 'ACTIVE':
            already_paid -= float(self.instance.amount or 0)

        new_total = already_paid + float(amount)
        if new_total > total_amount + 0.001:
            remaining = max(0.0, total_amount - already_paid)
            raise serializers.ValidationError(
                f"Déjà payé {already_paid:g} sur {total_amount:g} (reste {remaining:g} à encaisser). "
                f"Le montant de {float(amount):g} dépasserait la créance restante."
            )
        return data

class SaleSerializer(serializers.ModelSerializer):
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    payments = serializers.SerializerMethodField()
    class Meta:
        model = Sale
        fields = '__all__'
        read_only_fields = ['created_by']

    def get_payments(self, obj):
        active_payments = obj.payments.filter(status='ACTIVE').order_by('-payment_date', '-created_at')
        return SalePaymentSerializer(active_payments, many=True).data

    def validate(self, data):
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot and lot.status == 'ARCHIVE':
            raise serializers.ValidationError("Ce lot est archivé. Réactivez-le pour effectuer des modifications.")
        if lot and lot.status == 'TERMINE':
            raise serializers.ValidationError("Ce lot est terminé. Réactivez-le pour effectuer des modifications.")

        # Note: Validation of amount_paid vs total_amount is now handled at the payment level

        if lot and data.get('status', self.instance.status if self.instance else 'ACTIVE') == 'ACTIVE':
            product_type = data.get('product_type', self.instance.product_type if self.instance else 'NORMAL')
            # Pour les ventes d'œufs, valider le stock d'œufs
            if product_type in ['NORMAL', 'BROKEN']:
                mock = Sale(date=data.get('date', self.instance.date if self.instance else None), quantity=data.get('quantity', self.instance.quantity if self.instance else 0), product_type=product_type)
                ok, err = validate_egg_stock_integrity(lot, product_type, exclude_id=getattr(self.instance, 'id', None), mock_item=mock, is_prod=False)
                if not ok: raise serializers.ValidationError(err)
            # Pour les ventes de poules (CHICKEN), valider le stock de poules
            elif product_type == 'CHICKEN':
                from .models import ChickenMovement
                mock_movement = ChickenMovement(type='VENTE', quantity=data.get('quantity', self.instance.quantity if self.instance else 0), date=data.get('date', self.instance.date if self.instance else None))
                movement_id = self.instance.chicken_movement.id if self.instance and hasattr(self.instance, 'chicken_movement') and self.instance.chicken_movement else None
                ok, err = validate_bird_stock_integrity(lot, exclude_id=movement_id, mock_movement=mock_movement)
                if not ok: raise serializers.ValidationError(err)
        return data

class ChickenMovementSerializer(serializers.ModelSerializer):
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    class Meta:
        model = ChickenMovement
        fields = '__all__'
        read_only_fields = ['created_by']
    def validate(self, data):
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot and lot.status == 'ARCHIVE':
            raise serializers.ValidationError("Ce lot est archivé. Réactivez-le pour effectuer des modifications.")
        if lot and lot.status == 'TERMINE':
            # Les mouvements (AJOUT/GUERI) peuvent réactiver un lot terminé
            mvt_type = data.get('type', self.instance.type if self.instance else None)
            if mvt_type not in ('AJOUT', 'GUERI'):
                raise serializers.ValidationError("Ce lot est terminé. Utilisez un mouvement AJOUT pour le réactiver.")
        if lot and data.get('status', self.instance.status if self.instance else 'ACTIVE') == 'ACTIVE':
            mvt_type = data.get('type', self.instance.type if self.instance else None)
            mvt_qty = data.get('quantity', self.instance.quantity if self.instance else 0)

            # 🔧 Validation capacité ferme pour les mouvements AJOUT
            if mvt_type == 'AJOUT' and int(mvt_qty or 0) > 0:
                farm = lot.farm
                capacity = getattr(farm, 'capacity', 0) or 0
                if capacity > 0:
                    from .models import Lot
                    other_lots_total = Lot.objects.filter(farm=farm, status='ACTIF').exclude(id=lot.id).aggregate(Sum('current_quantity'))['current_quantity__sum'] or 0
                    new_total = other_lots_total + (lot.current_quantity or 0) + int(mvt_qty)
                    if new_total > capacity:
                        raise serializers.ValidationError(
                            f"AJOUT refusé : capacité ferme dépassée. "
                            f"{other_lots_total + (lot.current_quantity or 0)} poules existantes + {mvt_qty} = {new_total} > capacité {capacity}."
                        )

            mock = ChickenMovement(type=mvt_type, quantity=mvt_qty, date=data.get('date', self.instance.date if self.instance else None))
            ok, err = validate_health_integrity(lot, exclude_id=getattr(self.instance, 'id', None), mock_movement=mock)
            if not ok: raise serializers.ValidationError(err)
            ok, err = validate_bird_stock_integrity(lot, exclude_id=getattr(self.instance, 'id', None), mock_movement=mock)
            if not ok: raise serializers.ValidationError(err)
        return data

class FeedSerializer(serializers.ModelSerializer):
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    class Meta:
        model = Feed
        fields = '__all__'
        read_only_fields = ['created_by']
    def validate(self, data):
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot and lot.status == 'ARCHIVE':
            raise serializers.ValidationError("Ce lot est archivé. Réactivez-le pour effectuer des modifications.")
        if lot and lot.status == 'TERMINE':
            raise serializers.ValidationError("Ce lot est terminé. Réactivez-le pour effectuer des modifications.")
        f_type = data.get('feed_type', self.instance.feed_type if self.instance else None)
        if lot and f_type and data.get('status', self.instance.status if self.instance else 'ACTIVE') == 'ACTIVE':
            mock = Feed(date=data.get('date', self.instance.date if self.instance else None), quantity_kg=data.get('quantity_kg', self.instance.quantity_kg if self.instance else 0), feed_type=f_type)
            # Aliment préparé : consomme la réserve du lot si elle existe, sinon le stock général ferme.
            reserve_lot = lot if PreparedFeedInventory.objects.filter(farm=lot.farm, lot=lot, feed_name=f_type).exists() else None
            ok, err = validate_inventory_integrity(lot.farm, 'FEED', f_type, exclude_id=getattr(self.instance, 'id', None), mock_item=mock, is_purchase=False, lot=reserve_lot)
            if not ok: raise serializers.ValidationError(err)
        return data

    def create(self, validated_data):
        feed = Feed.objects.create(**validated_data)
        return feed

    def update(self, instance, validated_data):
        # Update the instance
        instance = super().update(instance, validated_data)
        return instance

class FeedPurchaseSerializer(serializers.ModelSerializer):
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    class Meta:
        model = FeedPurchase
        fields = '__all__'
        read_only_fields = ['created_by']
    def validate(self, data):
        # `fees` (transport, manutention…) est INCLUS dans total_price.
        fees = data.get('fees', self.instance.fees if self.instance else 0) or 0
        total = data.get('total_price', self.instance.total_price if self.instance else 0) or 0
        if fees < 0:
            raise serializers.ValidationError("Les frais ne peuvent pas être négatifs.")
        if fees > total:
            raise serializers.ValidationError("Les frais sont inclus dans le total payé : ils ne peuvent pas le dépasser.")
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot and lot.status == 'ARCHIVE':
            raise serializers.ValidationError("Ce lot est archivé. Réactivez-le pour effectuer des modifications.")
        if lot and lot.status == 'TERMINE':
            raise serializers.ValidationError("Ce lot est terminé. Réactivez-le pour effectuer des modifications.")
        f_type = data.get('feed_type', self.instance.feed_type if self.instance else None)
        farm = data.get('farm', self.instance.farm if self.instance else None) or (lot.farm if lot else None)
        if farm and f_type and data.get('status', self.instance.status if self.instance else 'ACTIVE') == 'ACTIVE':
            mock = FeedPurchase(date=data.get('date', self.instance.date if self.instance else None), quantity_kg=data.get('quantity_kg', self.instance.quantity_kg if self.instance else 0), feed_type=f_type)
            ok, err = validate_inventory_integrity(farm, 'FEED', f_type, exclude_id=getattr(self.instance, 'id', None), mock_item=mock, is_purchase=True)
            if not ok: raise serializers.ValidationError(err)
        return data

    def create(self, validated_data):
        purchase = FeedPurchase.objects.create(**validated_data)
        return purchase

    def update(self, instance, validated_data):
        # Update the instance
        instance = super().update(instance, validated_data)
        return instance

class HealthRecordSerializer(serializers.ModelSerializer):
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    class Meta:
        model = HealthRecord
        fields = '__all__'
        read_only_fields = ['created_by']
    def validate(self, data):
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot and lot.status == 'ARCHIVE':
            raise serializers.ValidationError("Ce lot est archivé. Réactivez-le pour effectuer des modifications.")
        if lot and lot.status == 'TERMINE':
            raise serializers.ValidationError("Ce lot est terminé. Réactivez-le pour effectuer des modifications.")
        p_name = data.get('product_name', self.instance.product_name if self.instance else None)
        if lot and p_name:
            # Récupérer l'unité du produit si existant dans l'inventaire de la FERME
            existing = HealthInventory.objects.filter(farm=lot.farm, product_name=p_name).first()
            if existing:
                data['unit'] = existing.unit

        if lot and p_name and data.get('status', self.instance.status if self.instance else 'ACTIVE') == 'ACTIVE':
            mock = HealthRecord(
                date=data.get('date', self.instance.date if self.instance else None),
                quantity=data.get('quantity', self.instance.quantity if self.instance else 0),
                product_name=p_name
            )
            ok, err = validate_inventory_integrity(lot.farm, 'HEALTH', p_name, exclude_id=getattr(self.instance, 'id', None), mock_item=mock, is_purchase=False)
            if not ok: raise serializers.ValidationError(err)
        return data

    def create(self, validated_data):
        record = HealthRecord.objects.create(**validated_data)
        return record

    def update(self, instance, validated_data):
        # Update the instance
        instance = super().update(instance, validated_data)
        return instance

class HealthPurchaseSerializer(serializers.ModelSerializer):
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    class Meta:
        model = HealthPurchase
        fields = '__all__'
        read_only_fields = ['created_by']
    def validate(self, data):
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot and lot.status == 'ARCHIVE':
            raise serializers.ValidationError("Ce lot est archivé. Réactivez-le pour effectuer des modifications.")
        if lot and lot.status == 'TERMINE':
            raise serializers.ValidationError("Ce lot est terminé. Réactivez-le pour effectuer des modifications.")
        p_name = data.get('product_name', self.instance.product_name if self.instance else None)

        farm = data.get('farm', self.instance.farm if self.instance else None) or (lot.farm if lot else None)
        # Produit déjà connu dans la FERME → on force le type et l'unité
        if farm and p_name:
            existing = HealthInventory.objects.filter(farm=farm, product_name=p_name).first()
            if existing:
                data['product_type'] = existing.product_type
                data['unit'] = existing.unit

        if farm and p_name and data.get('status', self.instance.status if self.instance else 'ACTIVE') == 'ACTIVE':
            mock = HealthPurchase(date=data.get('date', self.instance.date if self.instance else None), quantity=data.get('quantity', self.instance.quantity if self.instance else 0), product_name=p_name)
            ok, err = validate_inventory_integrity(farm, 'HEALTH', p_name, exclude_id=getattr(self.instance, 'id', None), mock_item=mock, is_purchase=True)
            if not ok: raise serializers.ValidationError(err)
        return data

    def create(self, validated_data):
        purchase = HealthPurchase.objects.create(**validated_data)
        return purchase

    def update(self, instance, validated_data):
        # Update the instance
        instance = super().update(instance, validated_data)
        return instance

class EmployeeSerializer(serializers.ModelSerializer):
    user_name = serializers.ReadOnlyField(source='user.name')
    user_email = serializers.ReadOnlyField(source='user.email')
    user_image = serializers.SerializerMethodField()
    user_phone = serializers.ReadOnlyField(source='user.phone')
    farm_name = serializers.ReadOnlyField(source='farm.name')
    lots_detail = serializers.SerializerMethodField()
    bonus_total = serializers.SerializerMethodField()
    last_bonus = serializers.SerializerMethodField()
    estimated_total = serializers.SerializerMethodField()

    def get_user_image(self, obj):
        request = self.context.get('request')
        if obj.user and obj.user.profile_image:
            if request:
                return request.build_absolute_uri(obj.user.profile_image.url)
            return obj.user.profile_image.url
        return None

    def get_lots_detail(self, obj):
        return [{'id': lot.id, 'name': lot.name} for lot in obj.lots.all()]

    def get_bonus_total(self, obj):
        result = obj.bonuses.filter(status='ACTIVE').aggregate(total=Sum('amount'))['total']
        return float(result) if result is not None else 0.0

    def get_last_bonus(self, obj):
        last = obj.bonuses.filter(status='ACTIVE').first()  # ordered by -date
        if last:
            return {
                'amount': float(last.amount),
                'bonus_type': last.bonus_type,
                'date': str(last.date),
                'reason': last.reason,
            }
        return None

    def get_estimated_total(self, obj):
        bonus_total = obj.bonuses.filter(status='ACTIVE').aggregate(total=Sum('amount'))['total'] or 0
        salary = obj.salary or 0
        return float(salary) + float(bonus_total)

    def validate(self, data):
        request = self.context.get('request')
        lots = data.get('lots')
        instance = self.instance
        farm = data.get('farm', getattr(instance, 'farm', None))

        if lots is not None:
            if farm is None:
                farm = getattr(instance, 'farm', None)
            invalid_lots = [lot for lot in lots if lot.farm_id != getattr(farm, 'id', None)]
            if invalid_lots:
                raise serializers.ValidationError({"lots": "Les lots assignés doivent appartenir à la même ferme que l'employé."})

        if request and request.user.role != 'PROPRIETAIRE':
            if 'salary' in data:
                raise serializers.ValidationError({"salary": "Seul un propriétaire peut modifier le salaire."})
            if 'lots' in data:
                raise serializers.ValidationError({"lots": "Seul un propriétaire peut modifier les lots assignés."})
        return data

    class Meta:
        model = Employee
        fields = '__all__'

class ExpenseSerializer(serializers.ModelSerializer):
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    class Meta:
        model = Expense
        fields = '__all__'
        read_only_fields = ['created_by']

    def validate(self, data):
        farm = data.get('farm', self.instance.farm if self.instance else None)
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot is not None and farm is not None and lot.farm_id != farm.id:
            raise serializers.ValidationError("Cette salle n'appartient pas à la ferme choisie.")
        return data

class ReminderSerializer(serializers.ModelSerializer):
    # 🔧 Sans ça, le frontend n'a que les ID (farm/lot) → cartes de rappel
    # affichant "Ferme #12" au lieu du nom réel pour un utilisateur normal.
    farm_name = serializers.ReadOnlyField(source='farm.name')
    lot_name = serializers.ReadOnlyField(source='lot.name')

    class Meta:
        model = Reminder
        fields = '__all__'
        read_only_fields = ['created_by', 'created_at', 'updated_at']

    def validate(self, data):
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot and lot.status == 'ARCHIVE':
            raise serializers.ValidationError("Ce lot est archivé. Réactivez-le pour effectuer des modifications.")
        if lot and lot.status == 'TERMINE':
            raise serializers.ValidationError("Ce lot est terminé. Réactivez-le pour effectuer des modifications.")
        return data

class ActivityLogSerializer(serializers.ModelSerializer):
    user_name = serializers.ReadOnlyField(source='user.name')
    lot_name = serializers.ReadOnlyField(source='lot.name')
    class Meta:
        model = ActivityLog
        fields = '__all__'

class PayrollSerializer(serializers.ModelSerializer):
    employee_name = serializers.ReadOnlyField(source='employee.user.name')
    employee_payment_frequency = serializers.ReadOnlyField(source='employee.payment_frequency')

    class Meta:
        model = Payroll
        fields = '__all__'

    def validate(self, data):
        employee = data.get('employee', getattr(self.instance, 'employee', None))
        date = data.get('date', getattr(self.instance, 'date', None))
        month = data.get('month', getattr(self.instance, 'month', None))
        period_key = data.get('period_key', getattr(self.instance, 'period_key', None))
        status = data.get('status', getattr(self.instance, 'status', 'ACTIVE'))

        if status == 'ACTIVE' and employee and date:
            freq = getattr(employee, 'payment_frequency', 'MENSUEL')
            computed_key = period_key or compute_period_key(freq, date)
            data['period_key'] = computed_key

            if not data.get('month'):
                data['month'] = compute_period_label(freq, date)

            query = Payroll.objects.filter(
                employee=employee,
                period_key=computed_key,
                status='ACTIVE'
            )
            if self.instance and self.instance.pk:
                query = query.exclude(pk=self.instance.pk)

            if query.exists():
                period_display = data.get('month') or computed_key
                raise serializers.ValidationError(
                    f"Un paiement actif existe déjà pour l'employé {employee.user.name} pour la période {period_display}."
                )

        return data

class TaskSerializer(serializers.ModelSerializer):
    employee_name = serializers.ReadOnlyField(source='employee.user.name')
    created_by_name = serializers.ReadOnlyField(source='created_by.name')
    farm_name = serializers.ReadOnlyField(source='farm.name')
    lot_name = serializers.ReadOnlyField(source='lot.name')
    task_type_label = serializers.SerializerMethodField()

    def get_task_type_label(self, obj):
        return obj.get_task_type_display()

    class Meta:
        model = Task
        fields = '__all__'
        read_only_fields = ['created_by']

class AttendanceSerializer(serializers.ModelSerializer):
    employee_name = serializers.ReadOnlyField(source='employee.user.name')
    lot_name = serializers.ReadOnlyField(source='lot.name')
    updated_by_name = serializers.ReadOnlyField(source='updated_by.name')

    class Meta:
        model = Attendance
        fields = [
            'id', 'employee', 'employee_name', 'lot', 'lot_name',
            'date', 'clock_in', 'clock_out', 'status', 'note',
            'updated_by', 'updated_by_name', 'created_at', 'updated_at'
        ]
        read_only_fields = ['updated_by', 'created_at', 'updated_at']

class EmployeeRequestSerializer(serializers.ModelSerializer):
    employee_name = serializers.ReadOnlyField(source='employee.user.name')
    farm_name = serializers.ReadOnlyField(source='farm.name')

    class Meta:
        model = EmployeeRequest
        fields = '__all__'
        read_only_fields = ['employee', 'farm', 'status', 'created_at', 'updated_at']

class FeedInventorySerializer(serializers.ModelSerializer):
    class Meta:
        model = FeedInventory
        fields = '__all__'

class HealthInventorySerializer(serializers.ModelSerializer):
    class Meta:
        model = HealthInventory
        fields = ['id', 'farm', 'product_name', 'product_type', 'quantity', 'unit', 'updated_at']

class HealthAlertSerializer(serializers.ModelSerializer):
    lot_name = serializers.ReadOnlyField(source='lot.name')
    quantity = serializers.ReadOnlyField(source='movement.quantity')
    date = serializers.ReadOnlyField(source='movement.date')
    created_by_name = serializers.ReadOnlyField(source='movement.created_by.name')
    farm_name = serializers.ReadOnlyField(source='farm.name')

    class Meta:
        model = HealthAlert
        fields = [
            'id', 'farm', 'farm_name', 'lot', 'lot_name',
            'type', 'color', 'is_viewed', 'created_at',
            'quantity', 'date', 'created_by_name'
        ]

class FeedPreparationIngredientSerializer(serializers.ModelSerializer):
    class Meta:
        model = FeedPreparationIngredient
        fields = ['material_name', 'quantity_used_kg']

class FeedPreparationSerializer(serializers.ModelSerializer):
    ingredients = FeedPreparationIngredientSerializer(many=True)
    created_by_name = serializers.ReadOnlyField(source='created_by.name')

    class Meta:
        model = FeedPreparation
        fields = ['id', 'farm', 'lot', 'feed_name', 'quantity_produced_kg', 'date', 'status', 'ingredients', 'created_by', 'created_by_name',
                  'extra_cost', 'ingredients_cost', 'total_cost', 'cost_per_kg', 'cost_complete']
        read_only_fields = ['created_by', 'ingredients_cost', 'total_cost', 'cost_per_kg', 'cost_complete']
        extra_kwargs = {'farm': {'required': False}}

    def validate(self, data):
        lot = data.get('lot', self.instance.lot if self.instance else None)
        farm = data.get('farm', self.instance.farm if self.instance else None) or (lot.farm if lot else None)
        if farm is None:
            raise serializers.ValidationError("Une ferme (ou un lot) est requise pour un mélange.")
        data['farm'] = farm
        if lot and lot.farm_id != farm.id:
            raise serializers.ValidationError("Le lot n'appartient pas à cette ferme.")
        if lot and lot.status == 'ARCHIVE':
            raise serializers.ValidationError("Ce lot est archivé. Réactivez-le pour effectuer des modifications.")
        if lot and lot.status == 'TERMINE':
            raise serializers.ValidationError("Ce lot est terminé. Réactivez-le pour effectuer des modifications.")
        ingredients = data.get('ingredients', [])

        from .models import FeedPreparationIngredient
        # Contrôle CHRONOLOGIQUE (comme achats/distributions) au lieu d'une simple
        # comparaison au stock instantané : sinon un mélange antidaté pouvait passer
        # (le stock ACTUEL de la matière suffit) alors qu'à SA date métier la matière
        # n'avait pas encore été achetée — la ferme se retrouvait avec un historique
        # incohérent qui bloquait ensuite tout nouvel achat de cette même matière
        # (le contrôle chronologique des achats détectait le trou dans le passé).
        prep_date = data.get('date', self.instance.date if self.instance else None)

        # En édition, recréditer les anciennes lignes d'ingrédient (une par matière —
        # l'UI ne permet pas de dupliquer un ingrédient dans un même mélange).
        old_ing_by_material: dict = {}
        if self.instance:
            for ing in FeedPreparationIngredient.objects.filter(preparation=self.instance):
                old_ing_by_material.setdefault(ing.material_name, ing.id)

        for ing in ingredients:
            material_name = ing.get('material_name')
            qty_needed = float(ing.get('quantity_used_kg') or 0)
            mock = _MockUsage(prep_date, qty_needed)
            ok, err = validate_raw_material_integrity(
                farm, material_name,
                exclude_id=old_ing_by_material.get(material_name),
                mock_item=mock, is_purchase=False,
            )
            if not ok:
                raise serializers.ValidationError(err)
        return data

    def create(self, validated_data):
        ingredients_data = validated_data.pop('ingredients')
        preparation = FeedPreparation.objects.create(**validated_data)

        for ingredient_data in ingredients_data:
            FeedPreparationIngredient.objects.create(preparation=preparation, **ingredient_data)

        self._refresh_costs(preparation)
        return preparation

    @staticmethod
    def _refresh_costs(preparation, old_name=None):
        # Les ingrédients n'existent qu'après create()/update() : le coût se
        # calcule ici (analyse, sans effet Finance), puis les distributions.
        from .costing import compute_preparation_cost, refresh_feed_costs
        compute_preparation_cost(preparation)
        refresh_feed_costs(preparation.farm, preparation.feed_name)
        if old_name and old_name != preparation.feed_name:
            refresh_feed_costs(preparation.farm, old_name)
        preparation.refresh_from_db()

    def update(self, instance, validated_data):
        # `ingredients` est un nested writable : DRF n'implémente pas update()
        # tout seul. On met à jour les champs simples puis on remplace
        # intégralement les ingrédients (delete + recreate). Les signaux
        # post_save/post_delete sur FeedPreparation(Ingredient) recalculent
        # ensuite les inventaires matières premières + aliment préparé.
        ingredients_data = validated_data.pop('ingredients', None)
        old_name = instance.feed_name
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if ingredients_data is not None:
            instance.ingredients.all().delete()
            for ingredient_data in ingredients_data:
                FeedPreparationIngredient.objects.create(preparation=instance, **ingredient_data)

        self._refresh_costs(instance, old_name=old_name)
        return instance


class PreparedFeedInventorySerializer(serializers.ModelSerializer):
    class Meta:
        model = PreparedFeedInventory
        fields = '__all__'

class BonusSerializer(serializers.ModelSerializer):
    employee_name = serializers.ReadOnlyField(source='employee.user.name')
    employee_farm = serializers.ReadOnlyField(source='employee.farm.name')
    bonus_type_label = serializers.SerializerMethodField()

    def get_bonus_type_label(self, obj):
        labels = {
            'PERFORMANCE': 'Prime performance',
            'EXCEPTIONNEL': 'Prime exceptionnelle',
            'AUTRE': 'Autre',
        }
        return labels.get(obj.bonus_type, obj.bonus_type)

    class Meta:
        model = Bonus
        fields = '__all__'
        read_only_fields = ['created_by', 'created_at']


class ContactMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContactMessage
        fields = ['name', 'email', 'subject', 'message']

    def validate_name(self, v):
        v = (v or '').strip()
        if len(v) < 2:
            raise serializers.ValidationError("Veuillez indiquer votre nom.")
        return v

    def validate_message(self, v):
        v = (v or '').strip()
        if len(v) < 10:
            raise serializers.ValidationError("Votre message doit contenir au moins 10 caractères.")
        if len(v) > 5000:
            raise serializers.ValidationError("Votre message est trop long (5000 caractères maximum).")
        return v


class StockAdjustmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = StockAdjustment
        fields = ['id', 'farm', 'item_type', 'item_name', 'quantity_delta', 'date', 'reason',
                  'status', 'created_by', 'created_at', 'updated_at']
        read_only_fields = ['status', 'created_by', 'created_at', 'updated_at']

    def validate_farm(self, farm):
        user = self.context['request'].user
        if farm.owner_id != user.id:
            raise serializers.ValidationError("Tu ne peux ajuster que le stock de tes propres fermes.")
        return farm

    def validate(self, data):
        if self.instance is not None:
            raise serializers.ValidationError("Un ajustement ne se modifie pas : annule-le et refais-en un.")
        delta = data.get('quantity_delta')
        if delta is None or float(delta) == 0:
            raise serializers.ValidationError("La quantité de l'ajustement ne peut pas être nulle.")
        name = (data.get('item_name') or '').strip()
        if not name:
            raise serializers.ValidationError("Indique l'article à ajuster.")
        data['item_name'] = name
        if float(delta) < 0:
            ok, err = validate_stock_adjustment(data['farm'], data['item_type'], name, data['date'], delta)
            if not ok:
                raise serializers.ValidationError(err)
        return data


def _check_auto_status(serializer, data):
    """Plans automatiques : seul ACTIVE / PAUSED se règle à la main (arrêt =
    DELETE) ; un plan arrêté ne se modifie plus."""
    if serializer.instance is not None and serializer.instance.status == 'ENDED':
        raise serializers.ValidationError("Ce plan est arrêté : crée-en un nouveau.")
    if 'status' in data and data['status'] not in ('ACTIVE', 'PAUSED'):
        raise serializers.ValidationError("Statut possible : actif ou en pause.")


class FeedPlanSerializer(serializers.ModelSerializer):
    lot_name = serializers.ReadOnlyField(source='lot.name')

    class Meta:
        model = FeedPlan
        fields = ['id', 'farm', 'lot', 'lot_name', 'feed_name', 'daily_qty_kg', 'times', 'start_date', 'end_date',
                  'status', 'last_run_date', 'last_message', 'created_at']
        read_only_fields = ['farm', 'last_run_date', 'last_message', 'created_at']

    def validate(self, data):
        _check_auto_status(self, data)
        user = self.context['request'].user
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot is None or lot.farm.owner_id != user.id:
            raise serializers.ValidationError("Choisis une de tes salles.")
        if lot.status != 'ACTIF':
            raise serializers.ValidationError("Cette salle n'est pas active.")
        qty = data.get('daily_qty_kg', self.instance.daily_qty_kg if self.instance else None)
        if qty is None or qty <= 0:
            raise serializers.ValidationError("La quantité par jour doit être supérieure à 0.")
        start = data.get('start_date', self.instance.start_date if self.instance else None)
        end = data.get('end_date', self.instance.end_date if self.instance else None)
        if start and start < lot.purchase_date:
            raise serializers.ValidationError("Le plan ne peut pas commencer avant l'arrivée des poules.")
        if start and end and end < start:
            raise serializers.ValidationError("La date de fin doit être après la date de début.")
        name = (data.get('feed_name') or (self.instance.feed_name if self.instance else '')).strip()
        if not FeedPreparation.objects.filter(farm=lot.farm, feed_name=name).exists():
            raise serializers.ValidationError(f"Aucun mélange « {name} » dans cette ferme : prépare-le d'abord.")
        if 'feed_name' in data:
            data['feed_name'] = name
        if 'times' in data:
            import re as _re
            parts = [p.strip() for p in (data['times'] or '').split(',') if p.strip()]
            if not parts:
                raise serializers.ValidationError("Indique au moins une heure de distribution.")
            if len(parts) > 6:
                raise serializers.ValidationError("6 distributions par jour au maximum.")
            clean = set()
            for p in parts:
                m = _re.fullmatch(r'([01]?\d|2[0-3])[:hH]([0-5]\d)', p)
                if not m:
                    raise serializers.ValidationError(f"Heure invalide : « {p} » (format 07:30).")
                clean.add(f"{int(m.group(1)):02d}:{m.group(2)}")
            data['times'] = ','.join(sorted(clean))
        data['farm'] = lot.farm
        return data


class RecurringChargeSerializer(serializers.ModelSerializer):
    lot_name = serializers.ReadOnlyField(source='lot.name')

    class Meta:
        model = RecurringCharge
        fields = ['id', 'farm', 'lot', 'lot_name', 'category', 'description', 'amount', 'start_date', 'end_date',
                  'status', 'created_at']
        read_only_fields = ['created_at']

    def validate(self, data):
        user = self.context['request'].user
        farm = data.get('farm', self.instance.farm if self.instance else None)
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if farm is None or farm.owner_id != user.id:
            raise serializers.ValidationError("Choisis une de tes fermes.")
        if lot is not None and lot.farm_id != farm.id:
            raise serializers.ValidationError("Cette salle n'appartient pas à la ferme choisie.")
        amount = data.get('amount', self.instance.amount if self.instance else None)
        if amount is None or amount <= 0:
            raise serializers.ValidationError("Le montant doit être supérieur à 0.")
        start = data.get('start_date', self.instance.start_date if self.instance else None)
        end = data.get('end_date', self.instance.end_date if self.instance else None)
        if start and end and end < start:
            raise serializers.ValidationError("La date de fin doit être après la date de début.")
        return data


class ProductionPlanSerializer(serializers.ModelSerializer):
    lot_name = serializers.ReadOnlyField(source='lot.name')

    class Meta:
        model = ProductionPlan
        fields = ['id', 'farm', 'lot', 'lot_name', 'daily_casiers', 'start_date', 'end_date', 'status',
                  'last_run_date', 'last_message', 'created_at']
        read_only_fields = ['farm', 'last_run_date', 'last_message', 'created_at']

    def validate(self, data):
        _check_auto_status(self, data)
        user = self.context['request'].user
        lot = data.get('lot', self.instance.lot if self.instance else None)
        if lot is None or lot.farm.owner_id != user.id:
            raise serializers.ValidationError("Choisis une de tes salles.")
        if lot.status != 'ACTIF':
            raise serializers.ValidationError("Cette salle n'est pas active.")
        qty = data.get('daily_casiers', self.instance.daily_casiers if self.instance else None)
        if qty is None or qty <= 0:
            raise serializers.ValidationError("Le nombre de casiers par jour doit être supérieur à 0.")
        if lot.current_quantity and float(qty) * 30 > lot.current_quantity:
            raise serializers.ValidationError(
                f"{qty} casiers = {int(float(qty) * 30)} œufs par jour : plus que les {lot.current_quantity} poules de la salle.")
        start = data.get('start_date', self.instance.start_date if self.instance else None)
        end = data.get('end_date', self.instance.end_date if self.instance else None)
        if start and start < lot.purchase_date:
            raise serializers.ValidationError("Le plan ne peut pas commencer avant l'arrivée des poules.")
        if start and end and end < start:
            raise serializers.ValidationError("La date de fin doit être après la date de début.")
        if self.instance is None and ProductionPlan.objects.filter(lot=lot, status__in=['ACTIVE', 'PAUSED']).exists():
            raise serializers.ValidationError("Cette salle a déjà une production automatique : modifie-la plutôt.")
        data['farm'] = lot.farm
        return data
