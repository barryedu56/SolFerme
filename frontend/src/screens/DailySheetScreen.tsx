/**
 * « Ma journée » : tout ce qui s'est passé dans une salle un jour donné, une
 * saisie rapide de la routine (œufs, cassés, morts), les raccourcis vers les
 * autres saisies, l'analyse du jour (coût de l'aliment, charges, marge, % de
 * ponte — estimation HORS Finance) et l'automatique (plan de distribution
 * journalier, charges journalières).
 *
 * Données : GET /lots/<id>/daily/?date= (calcul serveur). Les saisies passent
 * par les endpoints habituels (/productions/, /movements/…) → mêmes règles et
 * fonctionnement hors-ligne que les écrans dédiés.
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { View, Text, StyleSheet, Pressable, Alert, Platform, ActivityIndicator } from 'react-native';
import { MaterialIcons } from '@expo/vector-icons';
import { useFocusEffect } from '@react-navigation/native';
import NetInfo from '@react-native-community/netinfo';
import { useDataChange } from '../hooks/useDataChange';
import { useTheme } from '../context/ThemeContext';
import { useAuth } from '../context/AuthContext';
import { repositoryProvider } from '../repositories';
import { Screen, ScreenHeader, Card, StatTile, Chip, SectionHeader, Badge, space, radius } from '../components/ui';
import { Input } from '../components/Input';
import { Button } from '../components/Button';
import { DatePicker } from '../components/DatePicker';
import { formatNumber } from '../utils/formatters';
import { toast } from '../utils/toast';
import { getErrorMessage } from '../utils/errors';
import { exportDailySheet } from '../utils/reportGenerator';
import { useTranslation } from '../context/LanguageContext';

const iso = (d: Date) => d.toISOString().split('T')[0];
const shift = (day: string, n: number) => { const d = new Date(`${day}T12:00:00Z`); d.setUTCDate(d.getUTCDate() + n); return iso(d); };
const num = (v: string) => parseFloat((v || '').toString().replace(/\s/g, '').replace(',', '.')) || 0;
const gnf = (v: number | null | undefined) => (v === null || v === undefined ? '—' : `${formatNumber(Math.round(v))} GNF`);
const frDate = (day: string) => {
  const [y, m, d] = day.split('-');
  return `${d}/${m}/${y}`;
};

export const DailySheetScreen = ({ route, navigation }: any) => {
  const { theme } = useTheme();
  const { userRole } = useAuth() as any;
  const { t } = useTranslation();
  const isOwner = userRole === 'PROPRIETAIRE';
  const S = useMemo(() => createStyles(theme), [theme]);
  const { lotId, lotName, farmId, lotPurchaseDate } = route.params || {};

  const today = iso(new Date());
  const [day, setDay] = useState(today);
  const [data, setData] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Saisie rapide
  const [qCasiers, setQCasiers] = useState('');
  const [qCasses, setQCasses] = useState('');
  const [qMorts, setQMorts] = useState('');
  const [qNote, setQNote] = useState('');
  const [qSaving, setQSaving] = useState(false);

  // Nouveau plan / nouvelle charge
  const [planOpen, setPlanOpen] = useState(false);
  const [feedNames, setFeedNames] = useState<string[]>([]);
  const [pFeed, setPFeed] = useState('');
  const [pQty, setPQty] = useState('');
  const [pStart, setPStart] = useState(today);
  const [pEnd, setPEnd] = useState('');
  // Heures de distribution du plan (la quantité du jour est répartie entre elles)
  const [pTimes, setPTimes] = useState<string[]>(['07:00']);
  const [pNewTime, setPNewTime] = useState('');
  const [chargeOpen, setChargeOpen] = useState(false);
  const [cDesc, setCDesc] = useState('Salaire des employés');
  const [cAmount, setCAmount] = useState('');
  const [cScope, setCScope] = useState<'lot' | 'farm'>('lot');
  const [cStart, setCStart] = useState(today);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async (target: string) => {
    if (!lotId) return;
    try {
      setError(null);
      const res = await repositoryProvider.api.get<any>(`/lots/${lotId}/daily/`, { params: { date: target } });
      if (!res?.data || typeof res.data !== 'object' || !res.data.production) {
        throw new Error('offline');
      }
      setData(res.data);
    } catch (e: any) {
      setData(null);
      setError(e?.response
        ? getErrorMessage(e, 'Impossible de charger la journée.')
        : "La fiche du jour se calcule sur le serveur : connecte-toi à Internet pour l'afficher. Tu peux quand même saisir la journée ci-dessous.");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [lotId]);

  useEffect(() => { setLoading(true); load(day); }, [day, load]);
  useFocusEffect(useCallback(() => { load(day); }, [day, load]));

  // Retour du réseau : recharger la fiche (elle se calcule sur le serveur).
  useEffect(() => {
    let wasOffline = false;
    const unsubscribe = NetInfo.addEventListener((state) => {
      const online = !!state.isConnected && state.isInternetReachable !== false;
      if (!online) { wasOffline = true; return; }
      if (wasOffline) { wasOffline = false; setTimeout(() => load(day), 1500); }
    });
    return unsubscribe;
  }, [day, load]);

  // Saisies et fins de synchronisation (y compris celles faites hors ligne,
  // envoyées au retour du réseau) : la fiche se met à jour toute seule.
  const reloadOnChange = useCallback(() => { load(day); }, [day, load]);
  useDataChange(['productions', 'feeds', 'chicken_movements', 'health_records', 'sales', 'expenses'], reloadOnChange, 1200);

  const loadFeedNames = useCallback(async () => {
    try {
      const res = await repositoryProvider.api.get<any>('/prepared-feed-inventory/', { params: { lot: lotId, include_zero: true } });
      const list = Array.isArray(res.data) ? res.data : (res.data?.results || []);
      const names = Array.from(new Set(list.map((x: any) => x.feed_name).filter(Boolean))) as string[];
      setFeedNames(names);
      if (names.length && !pFeed) setPFeed(names[0]);
    } catch { setFeedNames([]); }
  }, [lotId, pFeed]);

  const notify = (title: string, msg: string) => {
    if (Platform.OS === 'web') alert(`${title}\n\n${msg}`);
    else Alert.alert(title, msg);
  };
  const confirm = (title: string, msg: string, run: () => void) => {
    if (Platform.OS === 'web') { if (window.confirm(`${title}\n\n${msg}`)) run(); return; }
    Alert.alert(title, msg, [{ text: 'Non', style: 'cancel' }, { text: 'Oui', style: 'destructive', onPress: run }]);
  };

  const goTo = (screen: string, extra: any = {}) =>
    navigation.navigate(screen, { lotId, lotName, farmId, lotPurchaseDate, ...extra });

  // ── Saisie rapide : œufs + cassés + morts en un seul bouton ──
  const saveQuick = async () => {
    const casiers = Math.round(num(qCasiers));
    const casses = Math.round(num(qCasses));
    const morts = Math.round(num(qMorts));
    if (!casiers && !casses && !morts) {
      toast.error('Saisie vide', 'Indique au moins les casiers ramassés, les œufs cassés ou les morts.');
      return;
    }
    if (lotPurchaseDate && day < lotPurchaseDate) {
      toast.error('Date impossible', "Ce jour est avant l'arrivée des poules.");
      return;
    }
    setQSaving(true);
    const done: string[] = [];
    const failed: string[] = [];
    if (casiers || casses) {
      try {
        await repositoryProvider.api.post('/productions/', {
          lot: lotId, date: day, casiers_produits: casiers, casiers_vendables: casiers,
          oeufs_casses: casses, note: qNote || '',
        });
        done.push(`${casiers} casier(s)`);
      } catch (e: any) { failed.push(`Production : ${getErrorMessage(e, 'échec')}`); }
    }
    if (morts) {
      try {
        await repositoryProvider.api.post('/movements/', { lot: lotId, date: day, type: 'MORT', quantity: morts, reason: qNote || '' });
        done.push(`${morts} mort(s)`);
      } catch (e: any) { failed.push(`Mortalité : ${getErrorMessage(e, 'échec')}`); }
    }
    setQSaving(false);
    if (failed.length) notify('Saisie incomplète', `${done.length ? `Enregistré : ${done.join(', ')}.\n\n` : ''}${failed.join('\n')}`);
    else toast.success('Journée enregistrée', done.join(', '));
    if (!failed.length) { setQCasiers(''); setQCasses(''); setQMorts(''); setQNote(''); }
    load(day);
  };

  // ── Plan de distribution ──
  const addTime = () => {
    const m = pNewTime.trim().match(/^([01]?\d|2[0-3])[:hH]([0-5]\d)$/);
    if (!m) { toast.error('Heure invalide', 'Exemple : 16:00'); return; }
    const hhmm = `${m[1].padStart(2, '0')}:${m[2]}`;
    if (pTimes.length >= 6) { toast.error('Trop de distributions', '6 par jour au maximum.'); return; }
    setPTimes(Array.from(new Set([...pTimes, hhmm])).sort());
    setPNewTime('');
  };
  const removeTime = (hhmm: string) => { if (pTimes.length > 1) setPTimes(pTimes.filter((x) => x !== hhmm)); };

  const createPlan = async () => {
    if (!pFeed || !(num(pQty) > 0)) { toast.error('Plan incomplet', 'Choisis un mélange et une quantité par jour.'); return; }
    setBusy(true);
    try {
      await repositoryProvider.api.post('/feed-plans/', {
        lot: lotId, feed_name: pFeed, daily_qty_kg: num(pQty), times: pTimes.join(','),
        start_date: pStart, end_date: pEnd || null,
      });
      toast.success('Plan créé', `${formatNumber(num(pQty))} kg de « ${pFeed} » par jour, à ${pTimes.join(' et ')}.`);
      setPlanOpen(false); setPQty(''); setPEnd(''); setPTimes(['07:00']);
      load(day);
    } catch (e: any) {
      notify('Plan refusé', getErrorMessage(e, "Impossible de créer le plan (une connexion Internet est nécessaire)."));
    } finally { setBusy(false); }
  };
  const stopPlan = (p: any) => confirm('Arrêter ce plan ?', `Plus de distribution automatique de « ${p.feed_name} ». Les distributions déjà faites restent.`, async () => {
    try { await repositoryProvider.api.delete(`/feed-plans/${p.id}/`); toast.success('Plan arrêté', p.feed_name); load(day); }
    catch (e: any) { notify('Erreur', getErrorMessage(e, "Impossible d'arrêter le plan.")); }
  });

  // ── Plans automatiques : modifier / pause / reprise (production et distribution) ──
  const [editKey, setEditKey] = useState<string | null>(null);
  const [editValue, setEditValue] = useState('');
  const planUrl = (kind: 'feed' | 'prod', id: number) => (kind === 'feed' ? `/feed-plans/${id}/` : `/production-plans/${id}/`);
  const patchPlan = async (kind: 'feed' | 'prod', id: number, body: any, okMsg: string) => {
    setBusy(true);
    try {
      await repositoryProvider.api.patch(planUrl(kind, id), body);
      toast.success(okMsg, '');
      setEditKey(null);
      load(day);
    } catch (e: any) {
      notify('Modification refusée', getErrorMessage(e, 'Impossible de modifier (une connexion Internet est nécessaire).'));
    } finally { setBusy(false); }
  };
  const togglePause = (kind: 'feed' | 'prod', p: any) => {
    const pausing = p.status === 'ACTIVE';
    patchPlan(kind, p.id, { status: pausing ? 'PAUSED' : 'ACTIVE' },
      pausing ? 'En pause : plus rien d\'automatique' : 'Repris (les jours de pause ne sont pas rattrapés)');
  };
  const saveQty = (kind: 'feed' | 'prod', p: any) => {
    const v = num(editValue);
    if (!(v > 0)) { toast.error('Quantité invalide', 'Indique un nombre supérieur à 0.'); return; }
    patchPlan(kind, p.id, kind === 'feed' ? { daily_qty_kg: v } : { daily_casiers: v }, 'Quantité modifiée (à partir du prochain enregistrement)');
  };

  // ── Production automatique ──
  const [prodOpen, setProdOpen] = useState(false);
  const [prQty, setPrQty] = useState('');
  const [prStart, setPrStart] = useState(today);
  const createProdPlan = async () => {
    if (!(num(prQty) > 0)) { toast.error('Plan incomplet', 'Indique le nombre de casiers par jour.'); return; }
    setBusy(true);
    try {
      await repositoryProvider.api.post('/production-plans/', { lot: lotId, daily_casiers: num(prQty), start_date: prStart });
      toast.success('Production automatique', `${formatNumber(num(prQty))} casiers enregistrés chaque jour.`);
      setProdOpen(false); setPrQty('');
      load(day);
    } catch (e: any) {
      notify('Plan refusé', getErrorMessage(e, 'Impossible de créer le plan (une connexion Internet est nécessaire).'));
    } finally { setBusy(false); }
  };
  const stopProdPlan = (p: any) => confirm('Arrêter la production automatique ?', 'Plus aucun enregistrement automatique. Les productions déjà enregistrées restent (modifiables).', async () => {
    try { await repositoryProvider.api.delete(`/production-plans/${p.id}/`); toast.success('Production automatique arrêtée', ''); load(day); }
    catch (e: any) { notify('Erreur', getErrorMessage(e, "Impossible d'arrêter le plan.")); }
  });

  // Boutons communs d'un plan automatique (propriétaire)
  const PlanControls = ({ kind, p, unit }: { kind: 'feed' | 'prod'; p: any; unit: string }) => {
    const key = `${kind}-${p.id}`;
    if (!isOwner) return null;
    if (editKey === key) {
      return (
        <View style={[S.twoCols, { alignItems: 'center', marginTop: 4 }]}>
          <View style={{ flex: 1 }}><Input placeholder={unit} value={editValue} onChangeText={setEditValue} isNumeric /></View>
          <Pressable onPress={() => saveQty(kind, p)}><Text style={S.addLink}>Enregistrer</Text></Pressable>
          <Pressable onPress={() => setEditKey(null)}><Text style={S.cancelLink}>Annuler</Text></Pressable>
        </View>
      );
    }
    return (
      <View style={{ flexDirection: 'row', gap: space.md, marginTop: 2 }}>
        <Pressable onPress={() => { setEditKey(key); setEditValue(String(kind === 'feed' ? p.daily_qty_kg : p.daily_casiers)); }}>
          <Text style={S.addLink}>Modifier</Text>
        </Pressable>
        <Pressable onPress={() => togglePause(kind, p)} disabled={busy}>
          <Text style={[S.addLink, { color: p.status === 'ACTIVE' ? '#F57C00' : '#2E7D32' }]}>{p.status === 'ACTIVE' ? 'Pause' : 'Reprendre'}</Text>
        </Pressable>
        <Pressable onPress={() => (kind === 'feed' ? stopPlan(p) : stopProdPlan(p))}>
          <Text style={[S.addLink, { color: theme.colors.danger }]}>Arrêter</Text>
        </Pressable>
      </View>
    );
  };

  // ── Charge journalière ──
  const createCharge = async () => {
    if (!cDesc.trim() || !(num(cAmount) > 0)) { toast.error('Charge incomplète', 'Indique une description et un montant par jour.'); return; }
    setBusy(true);
    try {
      await repositoryProvider.api.post('/recurring-charges/', {
        farm: farmId ?? data?.lot?.farm, lot: cScope === 'lot' ? lotId : null, category: "Main d'œuvre",
        description: cDesc.trim(), amount: num(cAmount), start_date: cStart,
      });
      toast.success('Charge ajoutée', `${gnf(num(cAmount))} par jour, comptés dans l'analyse.`);
      setChargeOpen(false); setCAmount('');
      load(day);
    } catch (e: any) {
      notify('Charge refusée', getErrorMessage(e, 'Impossible de créer la charge (une connexion Internet est nécessaire).'));
    } finally { setBusy(false); }
  };
  const stopCharge = (c: any) => confirm('Arrêter cette charge ?', `« ${c.description} » ne sera plus comptée dans l'analyse à partir d'aujourd'hui (les jours passés la gardent).`, async () => {
    try { await repositoryProvider.api.delete(`/recurring-charges/${c.id}/`); toast.success('Charge arrêtée', c.description); load(day); }
    catch (e: any) { notify('Erreur', getErrorMessage(e, "Impossible d'arrêter la charge.")); }
  });

  const d = data;
  const a = d?.analysis;
  const movementLabel: Record<string, string> = { MORT: 'Morts', MALADE: 'Malades', GUERI: 'Guéris', AJOUT: 'Ajoutés', VENTE: 'Vendus' };

  const Row = ({ left, right, sub, badge, color }: any) => (
    <View style={S.row}>
      <View style={{ flex: 1, minWidth: 0 }}>
        <Text style={S.rowText} numberOfLines={1}>{left}</Text>
        {!!sub && <Text style={S.rowSub} numberOfLines={2}>{sub}</Text>}
      </View>
      {!!badge && <Badge label={badge} color={theme.colors.primary} />}
      {right !== undefined && <Text style={[S.rowValue, color ? { color } : null]}>{right}</Text>}
    </View>
  );

  return (
    <Screen
      scroll
      width="narrow"
      refreshing={refreshing}
      onRefresh={() => { setRefreshing(true); load(day); }}
      header={
        <ScreenHeader
          title="Ma journée"
          subtitle={lotName || d?.lot?.name}
          onBack={() => navigation.goBack()}
          actions={isOwner && d ? [{ icon: 'file-download', label: "Télécharger l'analyse", onPress: () => exportDailySheet(d, t), tint: theme.colors.primary }] : []}
        />
      }
    >
      {/* ── Choix du jour ── */}
      <View style={S.dayBar}>
        <Pressable onPress={() => setDay(shift(day, -1))} hitSlop={10} style={S.dayBtn}>
          <MaterialIcons name="chevron-left" size={26} color={theme.colors.text} />
        </Pressable>
        <View style={{ flex: 1, alignItems: 'center' }}>
          <Text style={S.dayText}>{day === today ? "Aujourd'hui" : frDate(day)}</Text>
          {d?.production?.auto && <Text style={S.todayLink}>Production enregistrée automatiquement</Text>}
          {day !== today && (
            <Pressable onPress={() => setDay(today)}><Text style={S.todayLink}>Revenir à aujourd'hui</Text></Pressable>
          )}
        </View>
        <Pressable onPress={() => day < today && setDay(shift(day, 1))} hitSlop={10} style={[S.dayBtn, day >= today && { opacity: 0.3 }]}>
          <MaterialIcons name="chevron-right" size={26} color={theme.colors.text} />
        </Pressable>
      </View>

      {/* ── Saisie rapide ── */}
      <Card style={S.card}>
        <Text style={S.cardTitle}>Saisie rapide du {day === today ? 'jour' : frDate(day)}</Text>
        <View style={S.twoCols}>
          <View style={{ flex: 1 }}>
            <Text style={S.label}>Casiers ramassés</Text>
            <Input placeholder="0" value={qCasiers} onChangeText={setQCasiers} isNumeric />
          </View>
          <View style={{ flex: 1 }}>
            <Text style={S.label}>Œufs cassés</Text>
            <Input placeholder="0" value={qCasses} onChangeText={setQCasses} isNumeric />
          </View>
          <View style={{ flex: 1 }}>
            <Text style={S.label}>Morts</Text>
            <Input placeholder="0" value={qMorts} onChangeText={setQMorts} isNumeric />
          </View>
        </View>
        <Text style={S.label}>Remarque (facultatif)</Text>
        <Input placeholder="Chaleur, eau coupée…" value={qNote} onChangeText={setQNote} />
        <Button title="Enregistrer la journée" onPress={saveQuick} loading={qSaving} style={S.mainBtn} />
        <Text style={S.hint}>Les casiers sont comptés vendables. Pour le détail (en attente, conversion), utilise l'écran Production.</Text>
        <View style={S.shortcuts}>
          <Chip label="Distribution" icon="silo" onPress={() => goTo('ActionAlimentation')} />
          <Chip label="Soin" icon="medical-bag" onPress={() => goTo('ActionSante')} />
          <Chip label="Mouvement" icon="swap-horizontal" onPress={() => goTo('ActionMouvement')} />
          {isOwner && <Chip label="Vente" icon="cart-outline" onPress={() => goTo('ActionVente')} />}
          {isOwner && <Chip label="Dépense" icon="cash-minus" onPress={() => navigation.navigate('AddExpense', { farmId: farmId ?? d?.lot?.farm, lotId })} />}
        </View>
      </Card>

      {loading && !d ? (
        <ActivityIndicator style={{ marginTop: space.lg }} color={theme.colors.primary} />
      ) : error ? (
        <Card style={S.card}><Text style={S.hint}>{error}</Text></Card>
      ) : d ? (
        <>
          {/* ── Indicateurs ── */}
          <View style={S.tiles}>
            <StatTile label="Casiers" value={formatNumber(d.production.casiers)} icon="egg-outline" style={S.tile} />
            <StatTile label="Ponte" value={d.production.ponte_pct === null ? '—' : `${d.production.ponte_pct} %`} icon="chart-line" hint={`${formatNumber(d.lot.birds)} poules`} style={S.tile} />
            <StatTile label="Aliment" value={`${formatNumber(d.feed_kg)} kg`} icon="silo" style={S.tile} />
          </View>

          {/* ── Analyse ── */}
          {isOwner && a && (
            <Card style={S.card}>
              <Text style={S.cardTitle}>Analyse du jour</Text>
              <Row left="Recette estimée" sub={a.egg_price ? `${formatNumber(d.production.vendables)} casiers vendables × ${gnf(a.egg_price)}` : 'Aucune vente récente : prix du casier inconnu'} right={gnf(a.revenue_estimate)} />
              <Row left="Aliment distribué" right={`− ${gnf(a.feed_cost)}`} />
              {a.health_cost > 0 && <Row left="Soins" right={`− ${gnf(a.health_cost)}`} />}
              {(a.daily_charges_detail || []).map((c: any) => (
                <Row key={`c${c.id}`} left={c.description} sub={c.common ? `Charge commune, part de la salle (${a.common_share_pct} %)` : 'Charge journalière'} right={`− ${gnf(c.counted)}`} />
              ))}
              <Row left="Dépenses de la salle" right={`− ${gnf(a.lot_expenses)}`} />
              {a.common_expenses_share > 0 && <Row left="Part des dépenses communes" sub={`${a.common_share_pct} % (au prorata des poules)`} right={`− ${gnf(a.common_expenses_share)}`} />}
              <View style={S.divider} />
              <Row left="Marge du jour" right={a.margin === null ? '—' : gnf(a.margin)} color={a.margin === null ? undefined : (a.margin >= 0 ? '#2E7D32' : theme.colors.danger)} />
              <Row left="Coût par casier" right={gnf(a.cost_per_casier)} />
              {a.breakeven_casiers !== null && <Row left="Seuil de rentabilité" right={`${formatNumber(a.breakeven_casiers)} casiers`} />}
              <Text style={S.hint}>Estimation pour piloter la salle : elle n'ajoute ni ne retire rien dans la Finance. Touche ⬇ en haut pour la télécharger.</Text>
            </Card>
          )}

          {/* ── Détail ── */}
          <SectionHeader title="Alimentation" icon="silo" />
          <Card style={S.card}>
            {d.feeds.length === 0 ? <Text style={S.hint}>Aucune distribution ce jour.</Text> : d.feeds.map((f: any) => (
              <Row key={f.id} left={`${f.time ? `${f.time} · ` : ''}${f.feed_type}`} badge={f.auto ? 'Auto' : undefined}
                   right={`${formatNumber(f.quantity_kg)} kg${isOwner && f.cost !== undefined ? ` · ${gnf(f.cost)}` : ''}`} />
            ))}
          </Card>

          {(d.health.length > 0 || Object.keys(d.movements).length > 0) && (
            <>
              <SectionHeader title="Santé et mouvements" icon="medical-bag" />
              <Card style={S.card}>
                {d.health.map((h: any) => (
                  <Row key={h.id} left={h.product_name} right={`${formatNumber(h.quantity)} ${h.unit}${isOwner && h.cost !== undefined ? ` · ${gnf(h.cost)}` : ''}`} />
                ))}
                {Object.entries(d.movements).map(([t, q]: any) => <Row key={t} left={movementLabel[t] || t} right={formatNumber(q)} />)}
              </Card>
            </>
          )}

          {d.sales.length > 0 && (
            <>
              <SectionHeader title="Ventes du jour" icon="cart-outline" />
              <Card style={S.card}>
                {d.sales.map((s: any) => (
                  <Row key={s.id} left={s.product_type === 'CHICKEN' ? 'Poules' : s.product_type === 'BROKEN' ? 'Œufs cassés' : 'Casiers'}
                       right={`${formatNumber(s.quantity)}${isOwner && s.total !== undefined ? ` · ${gnf(s.total)}` : ''}`} />
                ))}
              </Card>
            </>
          )}

          {isOwner && d.expenses && (d.expenses.lot.length > 0 || d.expenses.common.length > 0) && (
            <>
              <SectionHeader title="Dépenses du jour" icon="cash-minus" />
              <Card style={S.card}>
                {d.expenses.lot.map((e: any) => <Row key={e.id} left={e.description} sub={e.category} right={gnf(e.amount)} />)}
                {d.expenses.common.map((e: any) => <Row key={e.id} left={e.description} sub={`${e.category} · commune à la ferme`} right={gnf(e.amount)} />)}
              </Card>
            </>
          )}

          {/* ── Tendance ── */}
          <SectionHeader title="7 derniers jours" icon="chart-bar" />
          <Card style={S.card}>
            {d.trend.map((tday: any) => (
              <View key={String(tday.date)} style={S.trendRow}>
                <Text style={S.trendDate}>{frDate(String(tday.date))}</Text>
                <View style={S.trendBarWrap}>
                  <View style={[S.trendBar, { width: `${Math.min(100, tday.ponte || 0)}%` }]} />
                </View>
                <Text style={S.trendValue}>{tday.ponte === null ? '—' : `${tday.ponte} %`}</Text>
              </View>
            ))}
            <Text style={S.hint}>Taux de ponte = casiers × 30 ÷ poules présentes.</Text>
          </Card>

          {/* ── Automatique ── */}
          <SectionHeader title="Automatique" icon="robot-outline" />
          <Card style={S.card}>
            <Text style={S.cardTitle}>Production automatique</Text>
            {(d.production_plans || []).length === 0 && (
              <Text style={S.hint}>Aucune. Enregistre tout seul les casiers ramassés chaque jour (ex. 17,5 par jour : 17 puis 18, la moyenne reste juste). Modifiable quand la ponte change.</Text>
            )}
            {(d.production_plans || []).map((p: any) => (
              <View key={`prod${p.id}`} style={S.autoItem}>
                <Row left={`${formatNumber(p.daily_casiers)} casiers/jour`} badge={p.status === 'PAUSED' ? 'En pause' : 'Actif'}
                     sub={`Depuis le ${frDate(String(p.start_date))}${p.end_date ? ` · jusqu'au ${frDate(String(p.end_date))}` : ''}`} />
                <PlanControls kind="prod" p={p} unit="casiers/jour" />
              </View>
            ))}
            {isOwner && (d.production_plans || []).length === 0 && !prodOpen && (
              <Pressable onPress={() => setProdOpen(true)}><Text style={S.addLink}>+ Production automatique</Text></Pressable>
            )}
            {isOwner && prodOpen && (
              <View style={S.form}>
                <Text style={S.label}>Casiers par jour</Text>
                <Input placeholder="17,5" value={prQty} onChangeText={setPrQty} isNumeric />
                <DatePicker label="À partir du" value={prStart} onChange={setPrStart} />
                <Button title="Activer" onPress={createProdPlan} loading={busy} style={S.mainBtn} />
                <Pressable onPress={() => setProdOpen(false)}><Text style={S.cancelLink}>Annuler</Text></Pressable>
                <Text style={S.hint}>Chaque production automatique reste modifiable (écran Production) si le ramassage réel diffère.</Text>
              </View>
            )}

            <View style={S.divider} />
            <Text style={S.cardTitle}>Distribution automatique</Text>
            {d.plans.length === 0 && <Text style={S.hint}>Aucun plan. Un plan distribue chaque jour la même quantité et retire du stock tout seul.</Text>}
            {d.plans.map((p: any) => (
              <View key={p.id} style={S.autoItem}>
                <Row left={`${formatNumber(p.daily_qty_kg)} kg/jour · ${p.feed_name}`}
                     badge={p.status === 'PAUSED' ? 'En pause' : (p.times || '').split(',').filter(Boolean).join(' · ')}
                     sub={`Stock : ${formatNumber(p.stock_kg)} kg${p.days_left !== null ? ` — environ ${p.days_left} jour(s)` : ''}${p.end_date ? ` · jusqu'au ${frDate(String(p.end_date))}` : ''}`} />
                {!!p.last_message && <Text style={[S.hint, { color: theme.colors.danger }]}>{p.last_message}</Text>}
                {p.days_left !== null && p.days_left <= 2 && !p.last_message && (
                  <Text style={[S.hint, { color: '#F57C00' }]}>Stock bientôt épuisé : prépare un nouveau mélange.</Text>
                )}
                <PlanControls kind="feed" p={p} unit="kg/jour" />
              </View>
            ))}
            {isOwner && !planOpen && (
              <Pressable onPress={() => { setPlanOpen(true); loadFeedNames(); }}><Text style={S.addLink}>+ Nouveau plan de distribution</Text></Pressable>
            )}
            {isOwner && planOpen && (
              <View style={S.form}>
                <Text style={S.label}>Mélange</Text>
                <View style={S.chips}>
                  {feedNames.length === 0
                    ? <Text style={S.hint}>Aucun mélange pour cette salle : prépare-le d'abord (Alimentation → Mélange).</Text>
                    : feedNames.map((n) => <Chip key={n} label={n} active={pFeed === n} onPress={() => setPFeed(n)} />)}
                </View>
                <Text style={S.label}>Quantité par jour (kg)</Text>
                <Input placeholder="100" value={pQty} onChangeText={setPQty} isNumeric />
                <Text style={S.label}>Heures de distribution</Text>
                <View style={S.chips}>
                  {pTimes.map((hh) => <Chip key={hh} label={pTimes.length > 1 ? `${hh}  ✕` : hh} active onPress={() => removeTime(hh)} />)}
                </View>
                <View style={[S.twoCols, { alignItems: 'center', marginTop: 6 }]}>
                  <View style={{ flex: 1 }}>
                    <Input placeholder="16:00" value={pNewTime} onChangeText={setPNewTime} maxLength={5} />
                  </View>
                  <Pressable onPress={addTime}><Text style={S.addLink}>+ Ajouter l'heure</Text></Pressable>
                </View>
                {num(pQty) > 0 && (
                  <Text style={S.hint}>
                    {pTimes.length > 1
                      ? `Soit ${formatNumber(Math.round((num(pQty) / pTimes.length) * 100) / 100)} kg à ${pTimes.join(', ')}.`
                      : `${formatNumber(num(pQty))} kg à ${pTimes[0]}.`} Chaque distribution est faite une fois l'heure passée.
                  </Text>
                )}
                <DatePicker label="À partir du" value={pStart} onChange={setPStart} />
                <DatePicker label="Jusqu'au (facultatif)" value={pEnd} onChange={setPEnd} />
                {!!pEnd && <Pressable onPress={() => setPEnd('')}><Text style={S.cancelLink}>Sans date de fin</Text></Pressable>}
                <Button title="Créer le plan" onPress={createPlan} loading={busy} style={S.mainBtn} />
                <Pressable onPress={() => setPlanOpen(false)}><Text style={S.cancelLink}>Annuler</Text></Pressable>
                <Text style={S.hint}>Si le stock manque un jour, la distribution n'est pas faite et c'est signalé ici.</Text>
              </View>
            )}

            {isOwner && (
              <>
                <View style={S.divider} />
                <Text style={S.cardTitle}>Charges journalières (analyse)</Text>
                {(d.charges || []).length === 0 && <Text style={S.hint}>Aucune. Exemple : le salaire des employés, compté chaque jour dans l'analyse.</Text>}
                {(d.charges || []).map((c: any) => (
                  <View key={c.id} style={S.autoItem}>
                    <Row left={c.description} sub={c.lot ? 'Cette salle' : 'Toute la ferme'} right={`${gnf(c.amount)}/j`} />
                    <Pressable onPress={() => stopCharge(c)}><Text style={S.stopLink}>Arrêter</Text></Pressable>
                  </View>
                ))}
                {!chargeOpen ? (
                  <Pressable onPress={() => setChargeOpen(true)}><Text style={S.addLink}>+ Nouvelle charge journalière</Text></Pressable>
                ) : (
                  <View style={S.form}>
                    <Text style={S.label}>Description</Text>
                    <Input placeholder="Salaire des employés" value={cDesc} onChangeText={setCDesc} />
                    <Text style={S.label}>Montant par jour (GNF)</Text>
                    <Input placeholder="100 000" value={cAmount} onChangeText={setCAmount} isNumeric />
                    <Text style={S.label}>Concerne</Text>
                    <View style={S.chips}>
                      <Chip label="Cette salle" active={cScope === 'lot'} onPress={() => setCScope('lot')} />
                      <Chip label="Toute la ferme" active={cScope === 'farm'} onPress={() => setCScope('farm')} />
                    </View>
                    <DatePicker label="À partir du" value={cStart} onChange={setCStart} />
                    <Button title="Ajouter la charge" onPress={createCharge} loading={busy} style={S.mainBtn} />
                    <Pressable onPress={() => setChargeOpen(false)}><Text style={S.cancelLink}>Annuler</Text></Pressable>
                    <Text style={S.hint}>Analyse seulement : aucune dépense n'est créée dans la Finance.</Text>
                  </View>
                )}
              </>
            )}
          </Card>
        </>
      ) : null}
    </Screen>
  );
};

const createStyles = (theme: any) => StyleSheet.create({
  dayBar: { flexDirection: 'row', alignItems: 'center', backgroundColor: theme.colors.surface, borderRadius: radius.lg, padding: space.xs, marginBottom: space.md, borderWidth: StyleSheet.hairlineWidth, borderColor: theme.colors.border },
  dayBtn: { padding: 6 },
  dayText: { fontSize: 16, fontWeight: '800', color: theme.colors.text },
  todayLink: { fontSize: 12, color: theme.colors.primary, fontWeight: '700', marginTop: 2 },
  card: { padding: space.md, marginBottom: space.md },
  cardTitle: { fontSize: 15, fontWeight: '800', color: theme.colors.text, marginBottom: space.xs },
  label: { fontSize: 12.5, fontWeight: '700', color: theme.colors.textSecondary, marginTop: space.xs, marginBottom: 4 },
  twoCols: { flexDirection: 'row', gap: space.xs },
  mainBtn: { marginTop: space.sm, height: 50, borderRadius: radius.lg },
  hint: { fontSize: 12, color: theme.colors.textSecondary, marginTop: 6 },
  shortcuts: { flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginTop: space.sm },
  tiles: { flexDirection: 'row', gap: space.xs, marginBottom: space.md },
  tile: { flex: 1, minWidth: 0 },
  row: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingVertical: 6 },
  rowText: { fontSize: 14, fontWeight: '600', color: theme.colors.text },
  rowSub: { fontSize: 12, color: theme.colors.textSecondary, marginTop: 1 },
  rowValue: { fontSize: 14, fontWeight: '700', color: theme.colors.text },
  divider: { height: StyleSheet.hairlineWidth, backgroundColor: theme.colors.border, marginVertical: space.xs },
  trendRow: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingVertical: 3 },
  trendDate: { width: 84, fontSize: 12, color: theme.colors.textSecondary },
  trendBarWrap: { flex: 1, height: 8, borderRadius: 4, backgroundColor: theme.colors.border + '66', overflow: 'hidden' },
  trendBar: { height: 8, borderRadius: 4, backgroundColor: theme.colors.primary },
  trendValue: { width: 56, textAlign: 'right', fontSize: 12, fontWeight: '700', color: theme.colors.text },
  autoItem: { borderBottomWidth: StyleSheet.hairlineWidth, borderColor: theme.colors.border, paddingBottom: 6, marginBottom: 6 },
  stopLink: { color: theme.colors.danger, fontWeight: '700', fontSize: 13, marginTop: 2 },
  addLink: { color: theme.colors.primary, fontWeight: '800', fontSize: 14, marginTop: space.xs },
  cancelLink: { color: theme.colors.textSecondary, fontWeight: '700', fontSize: 13, marginTop: space.xs, textAlign: 'center' },
  form: { marginTop: space.xs },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: 6 },
});
