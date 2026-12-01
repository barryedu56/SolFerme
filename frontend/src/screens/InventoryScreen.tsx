import React, { useState, useEffect, useMemo } from 'react';
import { View, Text, StyleSheet, ScrollView, Pressable, RefreshControl, ActivityIndicator, Alert, Modal, Platform } from 'react-native';
import { MaterialIcons, MaterialCommunityIcons } from '@expo/vector-icons';
import { useTheme } from '../context/ThemeContext';
import { useAuth } from '../context/AuthContext';
import { repositoryProvider } from '../repositories';
import { useTranslation } from '../context/LanguageContext';
import { useBreakpoint } from '../hooks/useBreakpoint';
import { formatNumber } from '../utils/formatters';
import { generateInventoryPDF, exportMixCost } from '../utils/reportGenerator';
import { STOCK_THRESHOLDS } from '../constants/InventoryConstants';
import { Screen, ScreenHeader, Card, StatTile, Chip, SectionHeader, Badge, space, radius } from '../components/ui';
import { Input } from '../components/Input';
import { Button } from '../components/Button';
import { DatePicker } from '../components/DatePicker';
import { toast } from '../utils/toast';
import { getErrorMessage } from '../utils/errors';

const parseNum = (v: string) => parseFloat((v || '').toString().replace(/\s/g, '').replace(',', '.')) || 0;

const FEED_ICONS: Record<string, any> = { 'Maïs': 'corn', 'Tournesol': 'flower', 'Soja': 'leaf', 'Son': 'grain', 'Torto': 'seed-outline' };
const getFeedIcon = (name: string) => FEED_ICONS[name] || 'package-variant';

export const InventoryScreen = ({ navigation }: any) => {
  const { theme } = useTheme();
  const { userFarms, userRole } = useAuth() as any;
  const isOwner = userRole === 'PROPRIETAIRE';
  const { t } = useTranslation();
  const { isDesktop, isTablet } = useBreakpoint();
  const cols = isDesktop ? 3 : isTablet ? 2 : 1;
  const S = useMemo(() => createStyles(theme), [theme]);
  // Largeur de cellule explicite (indispensable sur Android/iOS : `flex` seul
  // dans un conteneur `flexWrap` s'effondre à 0 — quirk Yoga).
  const cellStyle: any = cols === 1
    ? { width: '100%' }
    : { flexBasis: cols === 3 ? '31%' : '47%', flexGrow: 1, minWidth: 0 };

  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [selectedFarm, setSelectedFarm] = useState<number | 'ALL'>('ALL');
  const [selectedLot, setSelectedLot] = useState<number | 'ALL'>('ALL');
  const [selectedType, setSelectedType] = useState<'ALL' | 'FEED' | 'HEALTH'>('ALL');
  const [sortBy, setSortBy] = useState<'name' | 'qty_desc' | 'qty_asc'>('name');
  const [inventory, setInventory] = useState({ rawMaterials: [] as any[], preparedFeeds: [] as any[], health: [] as any[] });

  const currentFarmLots = useMemo(() => {
    if (selectedFarm === 'ALL') return [];
    return userFarms?.find((f: any) => f.id === selectedFarm)?.lots || [];
  }, [selectedFarm, userFarms]);

  // On charge tout le stock accessible une seule fois (au montage / focus /
  // pull-to-refresh). Les filtres ferme/lot sont appliqués côté client
  // ci-dessous — le contenu change instantanément au clic, sans aller-retour
  // réseau pour chaque changement de filtre.
  const fetchData = async () => {
    try {
      setLoading(true);
      const params: any = { include_zero: true };
      const [rawRes, prepRes, healthRes] = await Promise.all([
        repositoryProvider.feedInventory.list(params),
        repositoryProvider.preparedFeedInventory.list(params),
        repositoryProvider.healthInventory.list(params),
      ]);
      setInventory({ rawMaterials: rawRes, preparedFeeds: prepRes, health: healthRes });
    } catch (e) {
      console.error('Stock error:', e);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => { fetchData(); }, []);
  const onRefresh = () => { setRefreshing(true); fetchData(); };

  // Correspondance lot -> ferme, pour filtrer par ferme sans info directe sur l'item.
  const lotToFarm = useMemo(() => {
    const map = new Map<number, number>();
    (userFarms || []).forEach((f: any) => (f.lots || []).forEach((l: any) => map.set(l.id, f.id)));
    return map;
  }, [userFarms]);
  const lotNameById = useMemo(() => {
    const map = new Map<number, string>();
    (userFarms || []).forEach((f: any) => (f.lots || []).forEach((l: any) => map.set(l.id, l.name)));
    return map;
  }, [userFarms]);

  // Matières premières & produits santé = stock FERME (le filtre lot ne s'applique pas).
  const filterFarmOnly = (items: any[]): any[] => {
    if (selectedFarm === 'ALL') return items;
    return items.filter((item) => (item.farm ?? lotToFarm.get(item.lot)) === selectedFarm);
  };
  // Aliment préparé = ferme + réserve de lot éventuelle. Filtre lot = réserve du lot OU stock général.
  const filterPrepared = (items: any[]): any[] => {
    let out = items;
    if (selectedFarm !== 'ALL') out = out.filter((item) => (item.farm ?? lotToFarm.get(item.lot)) === selectedFarm);
    if (selectedLot !== 'ALL') out = out.filter((item) => item.lot === selectedLot || item.lot == null);
    return out;
  };

  const filteredRaw = useMemo(() => filterFarmOnly(inventory.rawMaterials), [inventory.rawMaterials, selectedFarm, lotToFarm]);
  const filteredPrep = useMemo(() => filterPrepared(inventory.preparedFeeds), [inventory.preparedFeeds, selectedFarm, selectedLot, lotToFarm]);
  const filteredHealth = useMemo(() => filterFarmOnly(inventory.health), [inventory.health, selectedFarm, lotToFarm]);

  const sortFn = (a: any, b: any, getQty: (x: any) => number, getName: (x: any) => string) => {
    if (sortBy === 'name') return getName(a).localeCompare(getName(b));
    if (sortBy === 'qty_asc') return getQty(a) - getQty(b);
    return getQty(b) - getQty(a);
  };
  const sortedRaw = useMemo(() => [...filteredRaw].sort((a, b) => sortFn(a, b, (x) => x.quantity_kg, (x) => x.feed_type)), [filteredRaw, sortBy]);
  const sortedPrep = useMemo(() => [...filteredPrep].sort((a, b) => sortFn(a, b, (x) => x.quantity_kg, (x) => x.feed_name)), [filteredPrep, sortBy]);
  const sortedHealth = useMemo(() => [...filteredHealth].sort((a, b) => sortFn(a, b, (x) => x.quantity, (x) => x.product_name)), [filteredHealth, sortBy]);

  const totalFeed = filteredRaw.reduce((s, x) => s + parseFloat(x.quantity_kg || 0), 0) + filteredPrep.reduce((s, x) => s + parseFloat(x.quantity_kg || 0), 0);
  const totalHealth = filteredHealth.reduce((s, x) => s + parseFloat(x.quantity || 0), 0);

  const handleExportPDF = async () => {
    const hasData = inventory.rawMaterials.length > 0 || inventory.preparedFeeds.length > 0 || inventory.health.length > 0;
    if (!hasData) { Alert.alert(t('common.info') || 'Info', t('common.noData') || 'Aucune donnée à exporter.'); return; }
    const farmName = selectedFarm === 'ALL' ? (t('common.all') || 'Toutes') : userFarms?.find((f: any) => f.id === selectedFarm)?.name || '';
    const currentLots = userFarms?.find((f: any) => f.id === selectedFarm)?.lots || [];
    const lotName = selectedLot !== 'ALL' ? currentLots.find((l: any) => l.id === selectedLot)?.name : undefined;
    await generateInventoryPDF(
      { rawMaterials: sortedRaw, preparedFeeds: sortedPrep, health: sortedHealth },
      { farmName, lotName, dateStr: new Date().toLocaleString(t('common.dateLocale') || 'fr-FR'), totalFeed, totalHealth, thresholds: STOCK_THRESHOLDS },
      t,
    );
  };

  const status = (qty: number, type: 'feed' | 'health') => {
    const low = type === 'health' ? STOCK_THRESHOLDS.HEALTH : STOCK_THRESHOLDS.FEED;
    if (qty <= 0) return { label: t('inventory.outOfStock'), color: theme.colors.danger };
    if (qty < low) return { label: t('inventory.lowStock'), color: '#F57C00' };
    return { label: t('inventory.available'), color: '#2E7D32' };
  };

  const showFeed = selectedType === 'ALL' || selectedType === 'FEED';
  const showHealth = selectedType === 'ALL' || selectedType === 'HEALTH';

  const StockCard = ({ name, qty, unit, statusType, icon, sub, onOpen }: any) => {
    const n = parseFloat(qty);
    const st = status(n, statusType);
    return (
      <View style={cellStyle}>
        <Pressable onPress={onOpen} style={({ pressed }) => [{ opacity: pressed ? 0.7 : 1 }]}>
          <Card style={S.stock} padding={space.sm}>
            <View style={[S.stockIcon, { backgroundColor: st.color + '1F' }]}>
              <MaterialCommunityIcons name={icon} size={20} color={st.color} />
            </View>
            <View style={{ flex: 1, minWidth: 0 }}>
              <Text style={[S.stockName, { color: theme.colors.text }]} numberOfLines={1}>{name}</Text>
              {!!sub && <Text style={S.stockSub}>{sub}</Text>}
              <View style={{ marginTop: 4 }}><Badge label={st.label} color={st.color} /></View>
            </View>
            <View style={{ alignItems: 'flex-end' }}>
              <Text style={[S.stockQty, { color: st.color }]}>{formatNumber(n)}</Text>
              <Text style={S.stockUnit}>{unit}</Text>
              <MaterialIcons name="chevron-right" size={16} color={theme.colors.textSecondary} style={{ marginTop: 2 }} />
            </View>
          </Card>
        </Pressable>
      </View>
    );
  };

  // Ferme cible : ferme filtrée, sinon celle de l'item.
  const restockFarmId = (item?: any): number | undefined =>
    (selectedFarm !== 'ALL' ? selectedFarm : undefined) ?? item?.farm ?? lotToFarm.get(item?.lot);

  // ── Bon d'appro (multi-lignes) ──
  const openAppro = (type: 'feed' | 'health') =>
    navigation.navigate('Appro', { type, farmId: selectedFarm !== 'ALL' ? selectedFarm : undefined });

  // ── Fiche produit (au tap sur une carte) ──
  type DetailKind = 'feed' | 'health' | 'prepared';
  const [detail, setDetail] = useState<{ kind: DetailKind; item: any } | null>(null);
  const [qaQty, setQaQty] = useState('');
  const [qaPrice, setQaPrice] = useState('');
  const [qaFees, setQaFees] = useState('');
  const [qaMode, setQaMode] = useState<'total' | 'unit'>('total');
  const [qaSupplier, setQaSupplier] = useState('');
  const [qaDate, setQaDate] = useState(new Date().toISOString().split('T')[0]);
  const [qaSaving, setQaSaving] = useState(false);
  // Saisie en sacs / conditionnement (option)
  const [qaBags, setQaBags] = useState(false);
  const [qaBagCount, setQaBagCount] = useState('');
  const [qaBagSize, setQaBagSize] = useState('');

  // ── Correction de stock (ajustement) ──
  const [detailTab, setDetailTab] = useState<'restock' | 'adjust'>('restock');
  const [adjCounted, setAdjCounted] = useState('');
  const [adjReason, setAdjReason] = useState('Inventaire');
  const [adjNote, setAdjNote] = useState('');
  const [adjDate, setAdjDate] = useState(new Date().toISOString().split('T')[0]);
  const [adjSaving, setAdjSaving] = useState(false);
  const [adjHistory, setAdjHistory] = useState<any[]>([]);

  const adjItemType = (kind?: DetailKind) => (kind === 'health' ? 'HEALTH' : 'FEED');
  const adjItemName = (d: { kind: DetailKind; item: any }) => (d.kind === 'health' ? d.item.product_name : d.item.feed_type);
  const adjCurrentQty = (d: { kind: DetailKind; item: any }) =>
    parseFloat(d.kind === 'health' ? d.item.quantity : d.item.quantity_kg) || 0;

  const loadAdjustments = async (d: { kind: DetailKind; item: any }) => {
    const farmId = restockFarmId(d.item);
    if (!farmId || d.kind === 'prepared') { setAdjHistory([]); return; }
    try {
      const res = await repositoryProvider.api.get<any>('/stock-adjustments/', {
        params: { farm: farmId, item_type: adjItemType(d.kind), item_name: adjItemName(d) },
      });
      const list = Array.isArray(res.data) ? res.data : (res.data?.results || []);
      setAdjHistory(
        list
          .filter((a: any) => a.item_name === adjItemName(d) && a.item_type === adjItemType(d.kind))
          .sort((a: any, b: any) => String(b.date || '').localeCompare(String(a.date || '')) || (b.id - a.id))
          .slice(0, 5)
      );
    } catch { setAdjHistory([]); }
  };

  const openDetail = (kind: DetailKind, item: any) => {
    setQaQty(''); setQaPrice(''); setQaFees(''); setQaMode('total'); setQaSupplier('');
    setQaDate(new Date().toISOString().split('T')[0]);
    setQaBags(false); setQaBagCount(''); setQaBagSize('');
    setDetailTab('restock');
    setAdjCounted(''); setAdjReason('Inventaire'); setAdjNote('');
    setAdjDate(new Date().toISOString().split('T')[0]);
    setAdjHistory([]);
    setMixCost(null);
    setDetail({ kind, item });
    if (kind !== 'prepared') loadAdjustments({ kind, item });
  };

  const adjDelta = detail && adjCounted.trim() !== ''
    ? Math.round((parseNum(adjCounted) - adjCurrentQty(detail)) * 100) / 100
    : null;

  const submitAdjustment = async () => {
    if (!detail || adjSaving || detail.kind === 'prepared') return;
    const farmId = restockFarmId(detail.item);
    if (!farmId) { toast.error(t('common.error'), 'Ferme introuvable pour ce produit.'); return; }
    if (adjCounted.trim() === '' || parseNum(adjCounted) < 0) {
      toast.error(t('common.error'), 'Indique la quantité réellement présente (0 ou plus).');
      return;
    }
    if (!adjDelta) {
      toast.info(t('common.info'), 'Le stock est déjà à cette quantité : rien à corriger.');
      return;
    }
    setAdjSaving(true);
    const reason = adjNote.trim() ? `${adjReason} — ${adjNote.trim()}` : adjReason;
    try {
      await repositoryProvider.api.post('/stock-adjustments/', {
        farm: farmId,
        item_type: adjItemType(detail.kind),
        item_name: adjItemName(detail),
        quantity_delta: adjDelta,
        date: adjDate,
        reason,
      });
      toast.success(t('common.success'), `Stock de « ${adjItemName(detail)} » corrigé (${adjDelta > 0 ? '+' : ''}${formatNumber(adjDelta)}).`);
      setDetail(null);
      fetchData();
    } catch (e: any) {
      toast.error(t('common.actionImpossible'), getErrorMessage(e, 'Échec de la correction du stock.'));
    } finally {
      setAdjSaving(false);
    }
  };

  const cancelAdjustment = (adj: any) => {
    const run = async () => {
      try {
        await repositoryProvider.api.delete(`/stock-adjustments/${adj.id}/`);
        toast.success(t('common.success'), 'Correction annulée.');
        setDetail(null);
        fetchData();
      } catch (e: any) {
        toast.error(t('common.actionImpossible'), getErrorMessage(e, "Impossible d'annuler cette correction."));
      }
    };
    const msg = `Annuler la correction de ${Number(adj.quantity_delta) > 0 ? '+' : ''}${formatNumber(Number(adj.quantity_delta))} du ${adj.date} ?`;
    if (Platform.OS === 'web') { if (window.confirm(msg)) run(); return; }
    Alert.alert('Annuler la correction', msg, [
      { text: 'Non', style: 'cancel' },
      { text: 'Annuler la correction', style: 'destructive', onPress: run },
    ]);
  };

  const qaUnit = detail?.kind === 'feed' ? 'kg' : (detail?.item?.unit || 'unité');
  const qaEffectiveQty = qaBags ? parseNum(qaBagCount) * parseNum(qaBagSize) : parseNum(qaQty);
  const qaComputedTotal = qaMode === 'unit' ? qaEffectiveQty * parseNum(qaPrice) : parseNum(qaPrice);

  const submitRestock = async () => {
    if (!detail || qaSaving || detail.kind === 'prepared') return;
    const farmId = restockFarmId(detail.item);
    if (!farmId) { toast.error(t('common.error'), "Ferme introuvable pour ce produit."); return; }
    if (!(qaEffectiveQty > 0) || !(qaComputedTotal > 0)) {
      toast.error(t('common.error'), 'Renseignez une quantité et un prix valides.');
      return;
    }
    setQaSaving(true);
    const isFeed = detail.kind === 'feed';
    const payload: any = {
      farm: farmId,
      lot: null,
      date: qaDate,
      supplier: qaSupplier || undefined,
      // Frais (aliment uniquement) inclus dans le total payé.
      total_price: Math.round((qaComputedTotal + (isFeed ? parseNum(qaFees) : 0)) * 100) / 100,
      ...(isFeed ? { fees: Math.round(parseNum(qaFees) * 100) / 100 } : {}),
      unit_price: qaMode === 'unit' ? Math.round(parseNum(qaPrice) * 100) / 100 : null,
      ...(isFeed
        ? { feed_type: detail.item.feed_type, quantity_kg: qaEffectiveQty }
        : { product_name: detail.item.product_name, quantity: qaEffectiveQty, unit: detail.item.unit || 'Flacon', product_type: detail.item.product_type || 'Autre' }),
    };
    try {
      await repositoryProvider.api.post(isFeed ? '/feed-purchases/' : '/health-purchases/', payload);
      const nm = isFeed ? detail.item.feed_type : detail.item.product_name;
      toast.success(t('common.success'), `« ${nm} » réapprovisionné.`);
      setDetail(null);
      fetchData();
    } catch (e: any) {
      toast.error(t('common.actionImpossible'), getErrorMessage(e, 'Échec du réapprovisionnement.'));
    } finally {
      setQaSaving(false);
    }
  };

  // ── Analyse du coût du dernier mélange de ce nom (lecture seule, hors Finance) ──
  const [mixCost, setMixCost] = useState<any>(null);
  const [mixCostLoading, setMixCostLoading] = useState(false);
  const loadMixCost = async (item: any) => {
    const farmId = restockFarmId(item);
    if (!farmId) { toast.error(t('common.error'), 'Ferme introuvable pour ce mélange.'); return; }
    setMixCostLoading(true);
    try {
      const res = await repositoryProvider.api.get<any[]>('/feed-preparations/', { params: { farm: farmId } });
      const list = Array.isArray(res.data) ? res.data : ((res.data as any)?.results || []);
      const last = list
        .filter((p: any) => p.feed_name === item.feed_name && p.status !== 'ANNULEE' && Number(p.id) > 0)
        .filter((p: any) => (item.lot ? Number(p.lot) === Number(item.lot) : p.lot == null))
        .sort((a: any, b: any) => String(b.date || '').localeCompare(String(a.date || '')) || (b.id - a.id))[0];
      if (!last) { toast.info(t('common.info'), 'Aucun mélange synchronisé à analyser pour cet aliment.'); return; }
      const c = await repositoryProvider.api.get<any>(`/feed-preparations/${last.id}/cost/`);
      if (!c?.data?.ingredients) throw new Error('offline');
      setMixCost(c.data);
    } catch (e: any) {
      toast.error(t('common.error'), e?.response ? getErrorMessage(e, "Analyse indisponible.") : "L'analyse se calcule sur le serveur : connecte-toi à Internet.");
    } finally {
      setMixCostLoading(false);
    }
  };

  // ── Refaire un mélange : ouvre le formulaire pré-rempli du dernier mélange identique ──
  const [refaireLoading, setRefaireLoading] = useState(false);
  const refaireMelange = async (item: any) => {
    if (refaireLoading) return;
    const farmId = restockFarmId(item);
    if (!farmId) { toast.error(t('common.error'), "Ferme introuvable pour ce mélange."); return; }
    setRefaireLoading(true);
    try {
      const res = await repositoryProvider.api.get<any[]>('/feed-preparations/', { params: { farm: farmId } });
      const list = Array.isArray(res.data) ? res.data : ((res.data as any)?.results || []);
      const matches = list
        .filter((p: any) => p.feed_name === item.feed_name && (p.status === 'ACTIF' || p.status === 'ACTIVE'))
        .filter((p: any) => (item.lot ? Number(p.lot) === Number(item.lot) : (p.lot == null)))
        .sort((a: any, b: any) => String(b.date || b.created_at || '').localeCompare(String(a.date || a.created_at || '')));
      const src = matches[0] || list.filter((p: any) => p.feed_name === item.feed_name).sort((a: any, b: any) => String(b.date || '').localeCompare(String(a.date || '')))[0];
      if (!src) {
        toast.info(t('common.info'), "Aucun mélange précédent trouvé pour cet aliment. Créez-en un depuis Alimentation → Préparation.");
        return;
      }
      setDetail(null);
      // 'Preparation' est enregistré dans le stack principal (Inventory y est aussi) ;
      // 'ActionPreparation' vit dans le stack Fermes et n'est pas atteignable d'ici.
      navigation.navigate('Preparation', {
        farmId,
        item: {
          // pas d'id → PreparationScreen pré-remplit puis CRÉE un nouveau mélange
          feed_name: src.feed_name,
          quantity_produced_kg: src.quantity_produced_kg,
          lot: item.lot ?? src.lot ?? null,
          ingredients: src.ingredients || [],
        },
      });
    } catch (e: any) {
      toast.error(t('common.error'), getErrorMessage(e, "Impossible de récupérer le dernier mélange."));
    } finally {
      setRefaireLoading(false);
    }
  };


  return (
    <Screen
      scroll
      refreshing={refreshing}
      onRefresh={onRefresh}
      header={
        <ScreenHeader
          title={t('inventory.title')}
          onBack={() => navigation.goBack()}
          actions={[
            { icon: 'refresh', onPress: onRefresh, tint: theme.colors.primary },
            { icon: 'picture-as-pdf', onPress: handleExportPDF, tint: theme.colors.primary },
          ]}
        />
      }
    >
      {loading && !refreshing ? (
        <ActivityIndicator size="large" color={theme.colors.primary} style={{ marginTop: 60 }} />
      ) : (
        <>
          {/* Filtres */}
          <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ flexGrow: 0, flexShrink: 0 }} contentContainerStyle={S.chipRow}>
            <Chip label={t('common.all')} icon="home-group" active={selectedFarm === 'ALL'} onPress={() => { setSelectedFarm('ALL'); setSelectedLot('ALL'); }} />
            {userFarms?.map((f: any) => (
              <Chip key={f.id} label={f.name} active={selectedFarm === f.id} onPress={() => { setSelectedFarm(f.id); setSelectedLot('ALL'); }} />
            ))}
          </ScrollView>
          {selectedFarm !== 'ALL' && currentFarmLots.length > 0 && (
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ flexGrow: 0, flexShrink: 0 }} contentContainerStyle={[S.chipRow, { paddingTop: 0 }]}>
              <Chip label={t('lots.allLots')} active={selectedLot === 'ALL'} onPress={() => setSelectedLot('ALL')} />
              {currentFarmLots.map((lot: any) => (
                <Chip key={lot.id} label={lot.name} active={selectedLot === lot.id} onPress={() => setSelectedLot(lot.id)} />
              ))}
            </ScrollView>
          )}

          <View style={S.controls}>
            <View style={{ flexDirection: 'row', gap: 6, flex: 1, flexWrap: 'wrap' }}>
              <Chip label={t('common.all')} icon="view-grid-outline" active={selectedType === 'ALL'} onPress={() => setSelectedType('ALL')} />
              <Chip label={t('actions.nutrition')} icon="silo" active={selectedType === 'FEED'} onPress={() => setSelectedType('FEED')} />
              <Chip label={t('actions.health')} icon="medical-bag" active={selectedType === 'HEALTH'} onPress={() => setSelectedType('HEALTH')} color="#8E24AA" />
            </View>
            <View style={{ flexDirection: 'row', gap: 4 }}>
              {([['name', 'sort-by-alpha'], ['qty_desc', 'south'], ['qty_asc', 'north']] as [any, any][]).map(([val, icon]) => (
                <Pressable key={val} onPress={() => setSortBy(val)} style={[S.sortBtn, { borderColor: sortBy === val ? theme.colors.primary : theme.colors.border, backgroundColor: sortBy === val ? theme.colors.primary + '18' : theme.colors.surface }]}>
                  <MaterialIcons name={icon} size={16} color={sortBy === val ? theme.colors.primary : theme.colors.textSecondary} />
                </Pressable>
              ))}
            </View>
          </View>

          <View style={S.summary}>
            {showFeed && <StatTile label={t('lots.stockAliment')} value={`${formatNumber(totalFeed)} ${t('common.kg')}`} icon="silo" accent="#F57C00" />}
            {showHealth && <StatTile label={t('inventory.healthProducts')} value={formatNumber(totalHealth)} icon="medical-bag" accent="#8E24AA" />}
          </View>

          {(
            <>
              {showFeed && (
                <>
                  <SectionHeader title={t('inventory.rawMaterials')} icon="grain" action={{ label: '+ Bon d\'appro', onPress: () => openAppro('feed') }} />
                  {sortedRaw.length > 0
                    ? <View style={S.grid}>{sortedRaw.map((item, i) => <StockCard key={i} name={item.feed_type} qty={item.quantity_kg} unit={t('common.kg')} statusType="feed" icon={getFeedIcon(item.feed_type)} onOpen={() => openDetail('feed', item)} />)}</View>
                    : <Text style={S.emptyLine}>Aucune matière première. Touchez « Bon d'appro » pour en acheter.</Text>}
                </>
              )}
              {showFeed && sortedPrep.length > 0 && (
                <>
                  <SectionHeader title={t('inventory.preparedFeeds')} icon="blender-outline" />
                  <View style={S.grid}>{sortedPrep.map((item, i) => <StockCard key={i} name={item.feed_name} qty={item.quantity_kg} unit={t('common.kg')} statusType="feed" icon="food-variant" sub={item.lot ? `Réservé ${lotNameById.get(item.lot) || 'lot'}` : 'Ferme'} onOpen={() => openDetail('prepared', item)} />)}</View>
                </>
              )}
              {showHealth && (
                <>
                  <SectionHeader title={t('inventory.healthProductsTitle')} icon="medical-bag" action={{ label: '+ Bon d\'appro', onPress: () => openAppro('health') }} />
                  {sortedHealth.length > 0
                    ? <View style={S.grid}>{sortedHealth.map((item, i) => <StockCard key={i} name={item.product_name} qty={item.quantity} unit={item.unit || t('common.unit')} statusType="health" icon="pill" sub={item.product_type} onOpen={() => openDetail('health', item)} />)}</View>
                    : <Text style={S.emptyLine}>Aucun produit santé. Touchez « Bon d'appro » pour en acheter.</Text>}
                </>
              )}
            </>
          )}
        </>
      )}

      {/* ── Fiche produit ── */}
      <Modal visible={!!detail} transparent animationType="slide" onRequestClose={() => setDetail(null)}>
        <View style={S.qaOverlay}>
          <View style={S.qaCard}>
            <ScrollView keyboardShouldPersistTaps="handled" showsVerticalScrollIndicator={false}>
              {detail && (() => {
                const it = detail.item;
                const nm = detail.kind === 'feed' ? it.feed_type : detail.kind === 'health' ? it.product_name : it.feed_name;
                const q = parseFloat(detail.kind === 'health' ? it.quantity : it.quantity_kg) || 0;
                const st = status(q, detail.kind === 'health' ? 'health' : 'feed');
                const u = detail.kind === 'health' ? (it.unit || 'unité') : 'kg';
                return (
                  <>
                    <View style={S.qaHead}>
                      <View style={{ flex: 1, minWidth: 0 }}>
                        <Text style={S.qaTitle} numberOfLines={1}>{nm}</Text>
                        <View style={{ flexDirection: 'row', alignItems: 'baseline', flexWrap: 'wrap', gap: 8, marginTop: 6 }}>
                          <Text style={S.qaBig}>{formatNumber(q)} {u}</Text>
                          <Badge label={st.label} color={st.color} />
                        </View>
                        {detail.kind === 'prepared' && (
                          <Text style={S.qaSub}>{it.lot ? `Réservé ${lotNameById.get(it.lot) || 'lot'}` : 'Stock général de la ferme'}</Text>
                        )}
                        {detail.kind === 'health' && !!it.product_type && (
                          <Text style={S.qaSub}>{it.product_type}</Text>
                        )}
                      </View>
                      <Pressable onPress={() => setDetail(null)} hitSlop={10} style={{ padding: 4 }}>
                        <MaterialIcons name="close" size={22} color={theme.colors.textSecondary} />
                      </Pressable>
                    </View>

                    <View style={S.qaDivider} />

                    {detail.kind === 'prepared' ? (
                      <>
                        <Text style={S.qaSectionLabel}>Renouveler ce mélange</Text>
                        <Text style={S.qaHint}>Ouvre le formulaire de mélange pré-rempli avec la dernière recette (nom, lot, ingrédients). Ajustez les quantités puis validez.</Text>
                        <Button
                          title="Refaire ce mélange"
                          onPress={() => refaireMelange(it)}
                          loading={refaireLoading}
                          style={{ marginTop: space.sm, height: 52, borderRadius: radius.lg }}
                        />
                        {isOwner && (
                          <>
                            <View style={S.qaDivider} />
                            <Text style={S.qaSectionLabel}>Analyse du coût</Text>
                            {!mixCost ? (
                              <Button title="Voir le coût du dernier mélange" variant="outline" onPress={() => loadMixCost(it)} loading={mixCostLoading}
                                      style={{ marginTop: space.xs, height: 48, borderRadius: radius.lg }} />
                            ) : (
                              <>
                                <Text style={S.qaSub}>Mélange du {String(mixCost.date).split('-').reverse().join('/')} · {formatNumber(mixCost.quantity_produced_kg)} kg</Text>
                                {mixCost.ingredients.map((i: any) => (
                                  <View key={i.material_name} style={{ flexDirection: 'row', justifyContent: 'space-between', paddingVertical: 3 }}>
                                    <Text style={S.qaHint}>{i.material_name} · {formatNumber(i.quantity_kg)} kg{i.unit_cost !== null ? ` × ${formatNumber(Math.round(i.unit_cost))}` : ''}</Text>
                                    <Text style={S.qaHint}>{i.cost === null ? 'prix inconnu' : `${formatNumber(Math.round(i.cost))} GNF`}</Text>
                                  </View>
                                ))}
                                {mixCost.extra_cost > 0 && (
                                  <View style={{ flexDirection: 'row', justifyContent: 'space-between', paddingVertical: 3 }}>
                                    <Text style={S.qaHint}>Frais de préparation</Text>
                                    <Text style={S.qaHint}>{formatNumber(Math.round(mixCost.extra_cost))} GNF</Text>
                                  </View>
                                )}
                                <Text style={[S.qaCalc, { marginTop: 4 }]}>
                                  Total : {formatNumber(Math.round(mixCost.total_cost))} GNF · {formatNumber(Math.round(mixCost.cost_per_kg))} GNF/kg
                                </Text>
                                {!mixCost.cost_complete && <Text style={[S.qaHint, { color: '#B45309' }]}>Coût incomplet : un ingrédient n'a aucun prix d'achat.</Text>}
                                <Button title="Télécharger l'analyse" onPress={() => exportMixCost(mixCost, t)}
                                        style={{ marginTop: space.sm, height: 48, borderRadius: radius.lg }} />
                                <Text style={S.qaHint}>Analyse uniquement : rien n'est ajouté à la Finance.</Text>
                              </>
                            )}
                          </>
                        )}
                      </>
                    ) : (
                      <>
                        {isOwner && (
                          <View style={[S.qaSegment, { marginBottom: space.md }]}>
                            <Pressable style={[S.qaSegBtn, detailTab === 'restock' && S.qaSegBtnActive]} onPress={() => setDetailTab('restock')}>
                              <Text style={[S.qaSegText, detailTab === 'restock' && S.qaSegTextActive]}>Réapprovisionner</Text>
                            </Pressable>
                            <Pressable style={[S.qaSegBtn, detailTab === 'adjust' && S.qaSegBtnActive]} onPress={() => setDetailTab('adjust')}>
                              <Text style={[S.qaSegText, detailTab === 'adjust' && S.qaSegTextActive]}>Corriger le stock</Text>
                            </Pressable>
                          </View>
                        )}
                        {isOwner && detailTab === 'adjust' ? (
                          <>
                            <Text style={S.qaSectionLabel}>Corriger le stock</Text>
                            <Text style={S.qaHint}>
                              Saisis la quantité réellement présente (après comptage). L'écart est enregistré comme une correction datée, sans dépense ni achat.
                            </Text>
                            <Text style={S.qaLabel}>Quantité réelle ({u})</Text>
                            <Input placeholder={formatNumber(q)} value={adjCounted} onChangeText={setAdjCounted} isNumeric />
                            {adjDelta !== null && (
                              <Text style={[S.qaCalc, { color: adjDelta < 0 ? theme.colors.danger : adjDelta > 0 ? '#2E7D32' : theme.colors.textSecondary }]}>
                                {adjDelta === 0 ? 'Aucun écart' : `Écart : ${adjDelta > 0 ? '+' : ''}${formatNumber(adjDelta)} ${u}`}
                              </Text>
                            )}
                            <Text style={S.qaLabel}>Motif</Text>
                            <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginBottom: 8 }}>
                              {['Inventaire', 'Perte / casse', 'Périmé', 'Stock de départ', 'Erreur de saisie', 'Autre'].map((r) => (
                                <Chip key={r} label={r} active={adjReason === r} onPress={() => setAdjReason(r)} />
                              ))}
                            </View>
                            <Text style={S.qaLabel}>Précision (optionnel)</Text>
                            <Input placeholder="Ex. 2 flacons cassés au transport" value={adjNote} onChangeText={setAdjNote} />
                            <DatePicker label="Date" value={adjDate} onChange={setAdjDate} />
                            <Button title="Corriger le stock" onPress={submitAdjustment} loading={adjSaving} style={{ marginTop: space.sm, height: 52, borderRadius: radius.lg }} />

                            {adjHistory.length > 0 && (
                              <>
                                <Text style={[S.qaSectionLabel, { marginTop: space.md }]}>Dernières corrections</Text>
                                {adjHistory.map((a: any) => {
                                  const d = Number(a.quantity_delta);
                                  const cancelled = a.status === 'ANNULEE';
                                  return (
                                    <View key={a.id} style={{ flexDirection: 'row', alignItems: 'center', paddingVertical: 8, borderTopWidth: StyleSheet.hairlineWidth, borderColor: theme.colors.border, gap: 8 }}>
                                      <View style={{ flex: 1, minWidth: 0 }}>
                                        <Text style={{ fontWeight: '700', color: cancelled ? theme.colors.textSecondary : (d < 0 ? theme.colors.danger : '#2E7D32'), textDecorationLine: cancelled ? 'line-through' : 'none' }}>
                                          {d > 0 ? '+' : ''}{formatNumber(d)} {u}
                                        </Text>
                                        <Text style={S.qaHint} numberOfLines={2}>{a.date}{a.reason ? ` · ${a.reason}` : ''}{cancelled ? ' · annulée' : ''}</Text>
                                      </View>
                                      {!cancelled && (
                                        <Pressable onPress={() => cancelAdjustment(a)} hitSlop={8} style={{ padding: 4 }}>
                                          <Text style={{ color: theme.colors.danger, fontWeight: '700', fontSize: 12.5 }}>Annuler</Text>
                                        </Pressable>
                                      )}
                                    </View>
                                  );
                                })}
                              </>
                            )}
                          </>
                        ) : (
                      <>
                        <Text style={S.qaSectionLabel}>Réapprovisionner</Text>

                        <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8 }}>
                          <Text style={S.qaLabel}>Saisir en sacs / conditionnement</Text>
                          <Pressable
                            onPress={() => setQaBags(v => !v)}
                            style={[S.toggle, qaBags && S.toggleOn]}
                          >
                            <View style={[S.toggleKnob, qaBags && S.toggleKnobOn]} />
                          </Pressable>
                        </View>

                        {qaBags ? (
                          <>
                            <View style={S.qaRow}>
                              <View style={{ flex: 1, marginRight: 8 }}>
                                <Text style={S.qaLabel}>Nombre de sacs</Text>
                                <Input placeholder="0" value={qaBagCount} onChangeText={setQaBagCount} isNumeric />
                              </View>
                              <View style={{ flex: 1 }}>
                                <Text style={S.qaLabel}>Contenu / sac ({qaUnit})</Text>
                                <Input placeholder="0" value={qaBagSize} onChangeText={setQaBagSize} isNumeric />
                              </View>
                            </View>
                            <Text style={S.qaCalc}>= {formatNumber(qaEffectiveQty)} {qaUnit}</Text>
                          </>
                        ) : (
                          <>
                            <Text style={S.qaLabel}>Quantité ({qaUnit})</Text>
                            <Input placeholder="0" value={qaQty} onChangeText={setQaQty} isNumeric />
                          </>
                        )}

                        <Text style={S.qaLabel}>{qaMode === 'unit' ? `Prix / ${qaUnit}` : 'Prix total'} (GNF)</Text>
                        <Input placeholder="0" value={qaPrice} onChangeText={setQaPrice} isNumeric />
                        <View style={S.qaSegment}>
                          <Pressable style={[S.qaSegBtn, qaMode === 'total' && S.qaSegBtnActive]} onPress={() => setQaMode('total')}>
                            <Text style={[S.qaSegText, qaMode === 'total' && S.qaSegTextActive]}>Prix total</Text>
                          </Pressable>
                          <Pressable style={[S.qaSegBtn, qaMode === 'unit' && S.qaSegBtnActive]} onPress={() => setQaMode('unit')}>
                            <Text style={[S.qaSegText, qaMode === 'unit' && S.qaSegTextActive]}>Prix par {qaUnit}</Text>
                          </Pressable>
                        </View>
                        {qaMode === 'unit' && (
                          <Text style={S.qaCalc}>Total : {qaComputedTotal.toLocaleString('fr-FR')} GNF</Text>
                        )}

                        {detail.kind === 'feed' && (
                          <>
                            <Text style={S.qaLabel}>Frais : transport, manutention… (facultatif)</Text>
                            <Input placeholder="0" value={qaFees} onChangeText={setQaFees} isNumeric />
                            {parseNum(qaFees) > 0 && qaEffectiveQty > 0 && (
                              <Text style={S.qaCalc}>
                                Total payé : {Math.round(qaComputedTotal + parseNum(qaFees)).toLocaleString('fr-FR')} GNF · coût réel {Math.round((qaComputedTotal + parseNum(qaFees)) / qaEffectiveQty).toLocaleString('fr-FR')} GNF/kg
                              </Text>
                            )}
                          </>
                        )}

                        <Text style={S.qaLabel}>Fournisseur (optionnel)</Text>
                        <Input placeholder="Nom du fournisseur" value={qaSupplier} onChangeText={setQaSupplier} />
                        <DatePicker label="Date" value={qaDate} onChange={setQaDate} />

                        <Button title="Ajouter au stock" onPress={submitRestock} loading={qaSaving} style={{ marginTop: space.sm, height: 52, borderRadius: radius.lg }} />
                        <Text style={S.qaHint}>Le stock entre dans le stock général de la ferme. Pour imputer le coût à un lot, utilisez le « Bon d'appro ».</Text>
                      </>
                        )}
                      </>
                    )}
                  </>
                );
              })()}
            </ScrollView>
          </View>
        </View>
      </Modal>
    </Screen>
  );
};

const createStyles = (theme: any) => StyleSheet.create({
  chipRow: { flexDirection: 'row', gap: 8, paddingVertical: space.sm, alignItems: 'center' },
  controls: { flexDirection: 'row', alignItems: 'center', gap: 8, marginBottom: space.md, flexWrap: 'wrap' },
  sortBtn: { width: 34, height: 34, borderRadius: radius.sm, borderWidth: 1, alignItems: 'center', justifyContent: 'center' },
  summary: { flexDirection: 'row', gap: space.sm, marginBottom: space.xs },
  grid: { flexDirection: 'row', flexWrap: 'wrap', gap: space.sm },
  stock: { marginBottom: 0, flexDirection: 'row', alignItems: 'center', gap: space.sm, borderRadius: radius.md },
  stockIcon: { width: 42, height: 42, borderRadius: radius.md, alignItems: 'center', justifyContent: 'center' },
  stockName: { fontSize: 14, fontWeight: '700' },
  stockSub: { fontSize: 11, color: theme.colors.textSecondary, marginTop: 1 },
  stockQty: { fontSize: 19, fontWeight: '800' },
  stockUnit: { fontSize: 11, color: theme.colors.textSecondary, fontWeight: '600', marginTop: 2 },
  restockBtn: {
    flexDirection: 'row', alignItems: 'center', gap: 3,
    paddingHorizontal: 7, paddingVertical: 3, borderRadius: 10,
    backgroundColor: theme.colors.primary + '18',
  },
  restockText: { fontSize: 10, fontWeight: '800', color: theme.colors.primary },
  emptyLine: { fontSize: 13, color: theme.colors.textSecondary, fontStyle: 'italic', marginBottom: space.md, paddingHorizontal: 4 },
  qaOverlay: {
    flex: 1, backgroundColor: 'rgba(0,0,0,0.5)',
    justifyContent: Platform.OS === 'web' ? 'center' : 'flex-end',
    alignItems: 'center',
    padding: Platform.OS === 'web' ? space.md : 0,
  },
  qaCard: {
    backgroundColor: theme.colors.background,
    width: '100%', maxWidth: 460, alignSelf: 'center',
    borderRadius: Platform.OS === 'web' ? radius.xl : 0,
    borderTopLeftRadius: radius.xl, borderTopRightRadius: radius.xl,
    padding: 20, maxHeight: Platform.OS === 'web' ? '90%' : '88%',
    ...(Platform.OS === 'web' ? { borderWidth: 1, borderColor: theme.colors.border } : null),
  },
  qaHead: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 4, gap: 8 },
  qaTitle: { fontSize: 16, fontWeight: 'bold', color: theme.colors.text, flex: 1 },
  qaRow: { flexDirection: 'row' },
  qaLabel: { fontSize: 11, color: theme.colors.textSecondary, marginTop: 10, marginBottom: 4, fontWeight: '700', textTransform: 'uppercase' },
  qaSegment: { flexDirection: 'row', backgroundColor: theme.colors.surface, borderRadius: radius.md, borderWidth: 1, borderColor: theme.colors.border, padding: 3, marginTop: 4 },
  qaSegBtn: { flex: 1, paddingVertical: 8, alignItems: 'center', borderRadius: radius.sm },
  qaSegBtnActive: { backgroundColor: theme.colors.primary },
  qaSegText: { fontSize: 12, fontWeight: '700', color: theme.colors.textSecondary },
  qaSegTextActive: { color: '#fff' },
  qaCalc: { marginTop: 6, fontSize: 13, fontWeight: '700', color: theme.colors.primary, textAlign: 'right' },
  qaBig: { fontSize: 20, fontWeight: '900', color: theme.colors.text },
  qaSub: { fontSize: 12, color: theme.colors.textSecondary, marginTop: 4, fontWeight: '600' },
  qaDivider: { height: StyleSheet.hairlineWidth, backgroundColor: theme.colors.border, marginVertical: space.md },
  qaSectionLabel: { fontSize: 13, fontWeight: '900', color: theme.colors.text, textTransform: 'uppercase', letterSpacing: 0.3, marginBottom: space.sm },
  qaHint: { fontSize: 12, color: theme.colors.textSecondary, fontStyle: 'italic', marginTop: 8 },
  toggle: { width: 44, height: 26, borderRadius: 13, backgroundColor: theme.colors.border, padding: 3, justifyContent: 'center' },
  toggleOn: { backgroundColor: theme.colors.primary },
  toggleKnob: { width: 20, height: 20, borderRadius: 10, backgroundColor: '#fff' },
  toggleKnobOn: { alignSelf: 'flex-end' },
});
