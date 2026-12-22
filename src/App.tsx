import { FormEvent, useEffect, useMemo, useState } from 'react';

const API = import.meta.env.DEV ? 'http://localhost:8000' : '';
const ENTRY_TYPES = ['Contribution', 'Loan repayment', 'Loan given', 'Fine', 'Other'];

type Member = {
  id: string;
  name: string;
  phone: string;
  joined_date: string;
  active: number;
  total_contributed: number;
  amount_owed: number;
  months_behind: number;
  loan_balance: number;
  last_payment_date: string | null;
  verified_count: number;
  payment_count: number;
  verified_percent: number;
  status: string;
};

type Evidence = {
  id: string;
  raw_text: string;
  source: 'mpesa' | 'whatsapp';
  parsed_amount: number | null;
  parsed_date: string | null;
  parsed_member_id: string | null;
  parsed_mpesa_code: string | null;
  suggested_type: string | null;
  confidence: number;
  state: string;
  created_at: string;
};

type InboxItem = Evidence & { possible_matches: string[] };

type LedgerEntry = {
  id: string;
  date: string;
  amount_kes: number;
  member_id: string;
  type: string;
  method: 'mpesa' | 'cash' | 'other';
  note: string;
  created_at: string;
  evidence_ids: string[];
  evidence: Evidence[];
  verified_by_mpesa: boolean;
  period_month: string;
  is_voided: number;
  void_reason: string | null;
  edited: number;
};

type Rules = {
  monthly_contribution: number;
  due_day: number;
  grace_days: number;
  fine_amount: number;
};

type AppState = {
  members: Member[];
  rules: Rules;
  inbox: InboxItem[];
  evidence: Evidence[];
  ledger: LedgerEntry[];
  summary: { inbox_count: number; unreviewed_count: number; ledger_count: number };
};

type Dashboard = {
  segments: {
    expected: number;
    collected: number;
    pending: number;
    owed: number;
    percentages: Record<string, number>;
  };
  total_contributed: number;
  amount_owed: number;
  pending_this_month: number;
  loans_outstanding: number;
  needs_attention: Member[];
  members: Member[];
};

type AnalyticsPattern = {
  member_id: string;
  member_name: string;
  months?: number;
  partial_months?: number;
  months_observed?: number;
  previous_average_kes?: number;
  recent_average_kes?: number;
  latest_month?: string;
};

type Analytics = {
  forecast: {
    forecast_kes: number;
    target_kes: number;
    collected_so_far_kes: number;
    forecast_percent_of_target: number;
    members: { member_id: string; member_name: string; forecast_kes: number; target_kes: number }[];
  };
  health_score: {
    score: number;
    collection_rate_percent: number;
    verified_contribution_share_percent: number;
    on_time_payment_rate_percent: number;
  };
  member_patterns: {
    on_time_streaks: AnalyticsPattern[];
    consistently_partial_payers: AnalyticsPattern[];
    slipping: AnalyticsPattern[];
    recovered: AnalyticsPattern[];
  };
  cash_position: {
    recorded_position_kes: number;
    loans_outstanding_kes: number;
    loans_outstanding_share_percent: number | null;
    contributions_kes: number;
    loan_repayments_kes: number;
    fines_kes: number;
    loans_given_kes: number;
  };
  trend: { month: string; expected_kes: number; collected_kes: number }[];
  reconciliation: {
    unreviewed_inbox_items: number;
    unverified_entries: number;
    whatsapp_claims_without_mpesa: { item_id: string; member_id: string; member_name: string }[];
    whatsapp_claims_without_mpesa_count: number;
  };
  upcoming: {
    cycle_month: string;
    next_due_date: string;
    grace_period_end: string;
    days_until_due: number;
    days_until_grace_end: number;
  };
};

type Insight = {
  headline: string;
  insights: { text: string; severity: 'info' | 'watch' | 'urgent' }[];
  suggested_actions: string[];
  weekly_briefing: {
    what_changed: string;
    biggest_risk: string;
    actions: string[];
  };
  meeting_brief: string;
  ai_unavailable: boolean;
  ai_source?: 'groq' | 'basic_rules';
  ai_model?: string;
  ai_error?: string;
  disclaimer: string;
  cached: boolean;
};

type Reminder = {
  member_id: string;
  member_name: string;
  phone: string;
  amount_kes: number;
  amount_text: string;
  months: string[];
  language: 'en' | 'sw';
  tone: 'friendly' | 'firm';
  draft: string;
};

type InboxDraft = {
  amount_kes: string;
  date: string;
  member_id: string;
  type: string;
  period_month: string;
  note: string;
  linkedEvidence: string[];
  reviewedAmount?: boolean;
  reviewedDate?: boolean;
  reviewedMember?: boolean;
};

type EntryDraft = {
  amount_kes: string;
  date: string;
  member_id: string;
  type: string;
  note: string;
};

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof payload.detail === 'string' ? payload.detail : 'The request could not be completed.');
  }
  return payload as T;
}

function kes(value: number | null | undefined) {
  return new Intl.NumberFormat('en-KE', {
    style: 'currency', currency: 'KES', maximumFractionDigits: 0,
  }).format(value ?? 0);
}

function shortDate(value: string | null | undefined) {
  if (!value) return '—';
  const parsed = new Date(`${value.slice(0, 10)}T00:00:00`);
  return Number.isNaN(parsed.getTime()) ? value : new Intl.DateTimeFormat('en-KE', {
    day: 'numeric', month: 'short', year: 'numeric',
  }).format(parsed);
}

function monthLabel(value: string) {
  const parsed = new Date(`${value}-01T00:00:00`);
  return Number.isNaN(parsed.getTime()) ? value : new Intl.DateTimeFormat('en-KE', {
    month: 'long', year: 'numeric',
  }).format(parsed);
}

function shortMonth(value: string) {
  return new Intl.DateTimeFormat('en-KE', { month: 'short' }).format(new Date(`${value}-01T00:00:00`));
}

function whatsAppUrl(phone: string, message: string) {
  const digits = phone.replace(/\D/g, '');
  const number = digits.startsWith('0')
    ? `254${digits.slice(1)}`
    : digits.startsWith('254')
      ? digits
      : digits.length === 9
        ? `254${digits}`
        : digits;
  return /^254[17]\d{8}$/.test(number)
    ? `https://wa.me/${number}?text=${encodeURIComponent(message)}`
    : '';
}

function TrendChart({ trend }: { trend: Analytics['trend'] }) {
  const maxValue = Math.max(1, ...trend.flatMap((item) => [item.expected_kes, item.collected_kes]));
  const points = trend.map((item, index) => ({
    ...item,
    x: trend.length > 1 ? 28 + index * (304 / (trend.length - 1)) : 180,
    expectedY: 118 - item.expected_kes / maxValue * 94,
    collectedY: 118 - item.collected_kes / maxValue * 94,
  }));
  const expectedPoints = points.map((point) => `${point.x},${point.expectedY}`).join(' ');
  const collectedPoints = points.map((point) => `${point.x},${point.collectedY}`).join(' ');
  return (
    <div className="trend-wrap">
      <svg className="trend-chart" viewBox="0 0 360 156" role="img" aria-label="Six-month trend comparing expected and collected contributions">
        <line x1="20" y1="118" x2="340" y2="118" className="trend-axis" />
        <polyline points={expectedPoints} className="trend-line trend-expected" />
        <polyline points={collectedPoints} className="trend-line trend-collected" />
        {points.map((point) => <g key={point.month}>
          <circle cx={point.x} cy={point.expectedY} r="3" className="trend-point trend-expected-point" />
          <circle cx={point.x} cy={point.collectedY} r="3" className="trend-point trend-collected-point" />
          <text x={point.x} y="142" textAnchor="middle" className="trend-month">{shortMonth(point.month)}</text>
        </g>)}
      </svg>
      <div className="trend-legend"><span><i className="trend-key expected" />Expected</span><span><i className="trend-key collected" />Collected</span></div>
    </div>
  );
}

function monthsSince(joinedDate: string, entries: LedgerEntry[]) {
  const first = joinedDate.slice(0, 7);
  const last = new Date().toISOString().slice(0, 7);
  const months = new Set(entries.map((entry) => entry.period_month || entry.date.slice(0, 7)));
  const cursor = new Date(`${first}-01T00:00:00`);
  const finalMonth = new Date(`${last}-01T00:00:00`);
  while (cursor <= finalMonth) {
    months.add(cursor.toISOString().slice(0, 7));
    cursor.setMonth(cursor.getMonth() + 1);
  }
  return Array.from(months).sort().reverse();
}

function statusClass(status: string) {
  return status === 'Up to date' ? 'status-up' : status === 'Loan outstanding' ? 'status-loan' : 'status-behind';
}

function App() {
  const [tab, setTab] = useState(() => localStorage.getItem('chama-tab') || 'DASHBOARD');
  const [accountSection, setAccountSection] = useState('Inbox');
  const [state, setState] = useState<AppState | null>(null);
  const [dashboard, setDashboard] = useState<Dashboard | null>(null);
  const [analytics, setAnalytics] = useState<Analytics | null>(null);
  const [analyticsLoading, setAnalyticsLoading] = useState(true);
  const [analyticsError, setAnalyticsError] = useState('');
  const [period, setPeriod] = useState<'month' | 'all'>('month');
  const [insight, setInsight] = useState<Insight | null>(null);
  const [insightLoading, setInsightLoading] = useState(false);
  const [insightError, setInsightError] = useState('');
  const [reminders, setReminders] = useState<Reminder[]>([]);
  const [reminderTexts, setReminderTexts] = useState<Record<string, string>>({});
  const [editingReminders, setEditingReminders] = useState<Record<string, boolean>>({});
  const [reminderLanguage, setReminderLanguage] = useState<'en' | 'sw'>('en');
  const [reminderTone, setReminderTone] = useState<'friendly' | 'firm'>('friendly');
  const [reminderBusyId, setReminderBusyId] = useState('');
  const [reminderError, setReminderError] = useState('');
  const [askQuestion, setAskQuestion] = useState('');
  const [askAnswer, setAskAnswer] = useState<{ answer: string; covered: boolean; ai_unavailable: boolean } | null>(null);
  const [askLoading, setAskLoading] = useState(false);
  const [askError, setAskError] = useState('');
  const [selectedMemberId, setSelectedMemberId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [source, setSource] = useState<'mpesa' | 'whatsapp'>('mpesa');
  const [rawText, setRawText] = useState('');
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('All');
  const [sortKey, setSortKey] = useState<keyof Member>('amount_owed');
  const [sortDirection, setSortDirection] = useState<'asc' | 'desc'>('desc');
  const [inboxDrafts, setInboxDrafts] = useState<Record<string, InboxDraft>>({});
  const [entryDrafts, setEntryDrafts] = useState<Record<string, EntryDraft>>({});
  const [voidReasons, setVoidReasons] = useState<Record<string, string>>({});
  const [auditByEntry, setAuditByEntry] = useState<Record<string, { action: string; old_values: string; reason: string }[]>>({});
  const [editSearch, setEditSearch] = useState('');
  const [ledgerMonthFilter, setLedgerMonthFilter] = useState('all');
  const [paymentForm, setPaymentForm] = useState({ member_id: '', type: 'Contribution', amount_kes: '', date: new Date().toISOString().slice(0, 10), period_month: new Date().toISOString().slice(0, 7), method: 'cash', note: '' });
  const [memberForm, setMemberForm] = useState({ id: '', name: '', phone: '', joined_date: new Date().toISOString().slice(0, 10) });
  const [ruleForm, setRuleForm] = useState<Rules>({ monthly_contribution: 2000, due_day: 5, grace_days: 5, fine_amount: 500 });
  const [enteredApp, setEnteredApp] = useState(() => localStorage.getItem('chama-entered') === 'true');
  const [showGuide, setShowGuide] = useState(() => localStorage.getItem('chama-entered') === 'true' && localStorage.getItem('chama-guide-seen') !== 'true');
  const [guideStep, setGuideStep] = useState(0);

  async function loadState() {
    const loaded = await api<AppState>('/api/state');
    setState(loaded);
    setRuleForm(loaded.rules);
    setPaymentForm((previous) => ({ ...previous, member_id: previous.member_id || loaded.members[0]?.id || '' }));
    setInboxDrafts((previous) => {
      const next = { ...previous };
      for (const item of loaded.inbox) {
        if (!next[item.id]) {
          next[item.id] = {
            amount_kes: item.parsed_amount == null ? '' : String(item.parsed_amount),
            date: item.parsed_date || '',
            member_id: item.parsed_member_id || '',
            type: item.suggested_type || 'Contribution',
            period_month: item.parsed_date?.slice(0, 7) || new Date().toISOString().slice(0, 7),
            note: '',
            linkedEvidence: [],
          };
        }
      }
      return next;
    });
    setEntryDrafts((previous) => {
      const next = { ...previous };
      for (const entry of loaded.ledger) {
        if (!next[entry.id]) next[entry.id] = {
          amount_kes: String(entry.amount_kes), date: entry.date, member_id: entry.member_id, type: entry.type, note: entry.note,
        };
      }
      return next;
    });
  }

  async function loadDashboard(selectedPeriod = period) {
    setDashboard(await api<Dashboard>(`/api/dashboard?period=${selectedPeriod}`));
  }

  async function loadAnalytics() {
    setAnalyticsLoading(true);
    setAnalyticsError('');
    try {
      setAnalytics(await api<Analytics>('/api/analytics'));
    } catch (requestError) {
      setAnalyticsError(requestError instanceof Error ? requestError.message : 'Unable to load analytics.');
    } finally {
      setAnalyticsLoading(false);
    }
  }

  async function loadInsight(refresh = false) {
    setInsightLoading(true);
    setInsightError('');
    try {
      setInsight(await api<Insight>(`/api/insight${refresh ? '?refresh=true' : ''}`));
    } catch (requestError) {
      setInsightError(requestError instanceof Error ? requestError.message : 'Unable to load the treasurer insight.');
    } finally {
      setInsightLoading(false);
    }
  }

  async function loadReminders(language = reminderLanguage, tone = reminderTone) {
    setReminderError('');
    try {
      const result = await api<{ drafts: Reminder[] }>(
        `/api/reminders?language=${language}&tone=${tone}`,
      );
      const previousTemplates = new Map(reminders.map((item) => [item.member_id, item.draft]));
      setReminders(result.drafts);
      setReminderTexts((previous) => Object.fromEntries(
        result.drafts.map((reminder) => [
          reminder.member_id,
          previousTemplates.get(reminder.member_id) === reminder.draft
            ? previous[reminder.member_id] ?? reminder.draft
            : reminder.draft,
        ]),
      ));
    } catch (requestError) {
      setReminderError(requestError instanceof Error ? requestError.message : 'Unable to load reminder drafts.');
    }
  }

  async function refreshAll() {
    setError('');
    void loadAnalytics();
    void loadInsight();
    void loadReminders();
    try {
      await Promise.all([loadState(), loadDashboard(period)]);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to load ChamaLedger data.');
    }
  }

  useEffect(() => {
    void refreshAll();
  }, []);

  useEffect(() => {
    localStorage.setItem('chama-tab', tab);
  }, [tab]);

  useEffect(() => {
    void loadDashboard(period).catch((requestError: unknown) => {
      setError(requestError instanceof Error ? requestError.message : 'Unable to load dashboard.');
    });
  }, [period]);

  async function runAction(action: () => Promise<unknown>, successText?: string) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await action();
      if (successText) setNotice(successText);
      await refreshAll();
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'The request could not be completed.');
    } finally {
      setBusy(false);
    }
  }

  async function rewordReminder(reminder: Reminder) {
    setReminderBusyId(reminder.member_id);
    setReminderError('');
    try {
      const result = await api<{ draft: string; ai_error?: string }>(
        `/api/reminders/${reminder.member_id}/reword`,
        {
          method: 'POST',
          body: JSON.stringify({ language: reminderLanguage, tone: reminderTone }),
        },
      );
      setReminderTexts((current) => ({ ...current, [reminder.member_id]: result.draft }));
      if (result.ai_error) setReminderError(result.ai_error);
    } catch (requestError) {
      setReminderError(requestError instanceof Error ? requestError.message : 'Unable to reword this reminder.');
    } finally {
      setReminderBusyId('');
    }
  }

  async function askChama(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setAskLoading(true);
    setAskError('');
    setAskAnswer(null);
    try {
      setAskAnswer(await api<{ answer: string; covered: boolean; ai_unavailable: boolean }>('/api/ask', {
        method: 'POST',
        body: JSON.stringify({ question: askQuestion }),
      }));
    } catch (requestError) {
      setAskError(requestError instanceof Error ? requestError.message : 'Unable to answer this question.');
    } finally {
      setAskLoading(false);
    }
  }

  async function copyText(value: string, label: string) {
    try {
      await navigator.clipboard.writeText(value);
      setNotice(`${label} copied.`);
      setError('');
    } catch {
      setError(`Unable to copy the ${label.toLowerCase()}.`);
    }
  }

  async function importMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const result = await api<{ already_imported: boolean; ai_unavailable?: boolean }>('/api/inbox/import', {
        method: 'POST', body: JSON.stringify({ raw_text: rawText, source }),
      });
      if (result.already_imported) setNotice('Already imported');
      else if (result.ai_unavailable) setNotice('AI unavailable, using basic rules');
      else setNotice('Added to inbox for treasurer review.');
      setRawText('');
      await loadState();
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to import this message.');
    } finally {
      setBusy(false);
    }
  }

  function updateInboxDraft(id: string, key: keyof InboxDraft, value: string) {
    setInboxDrafts((drafts) => ({
      ...drafts,
      [id]: {
        ...drafts[id],
        [key]: value,
        ...(key === 'amount_kes' ? { reviewedAmount: true } : {}),
        ...(key === 'date' ? { reviewedDate: true } : {}),
        ...(key === 'member_id' ? { reviewedMember: true } : {}),
      },
    }));
  }

  async function saveInboxItem(item: InboxItem) {
    const draft = inboxDrafts[item.id];
    if (!draft || !draft.amount_kes || !draft.date || !draft.member_id || !draft.type || !draft.period_month) return;
    await runAction(() => api(`/api/inbox/${item.id}/record`, {
      method: 'POST',
      body: JSON.stringify({
        amount_kes: Number(draft.amount_kes), date: draft.date, member_id: draft.member_id,
        type: draft.type, period_month: draft.period_month, method: item.source === 'mpesa' ? 'mpesa' : 'other',
        note: draft.note, evidence_ids: [item.id, ...draft.linkedEvidence],
      }),
    }), 'Saved to ledger.');
  }

  async function submitPayment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await runAction(() => api('/api/ledger', {
      method: 'POST', body: JSON.stringify({ ...paymentForm, amount_kes: Number(paymentForm.amount_kes) }),
    }), 'Payment recorded by treasurer.');
    setPaymentForm((previous) => ({ ...previous, amount_kes: '', note: '' }));
  }

  async function editEntry(entry: LedgerEntry) {
    const draft = entryDrafts[entry.id];
    await runAction(() => api(`/api/ledger/${entry.id}`, {
      method: 'PUT', body: JSON.stringify({ ...draft, amount_kes: Number(draft.amount_kes) }),
    }), 'Record updated. Original values retained in the audit trail.');
  }

  async function voidEntry(entry: LedgerEntry) {
    const reason = voidReasons[entry.id]?.trim();
    if (!reason) {
      setError('Enter a reason before voiding this record.');
      return;
    }
    await runAction(() => api(`/api/ledger/${entry.id}/void`, {
      method: 'POST', body: JSON.stringify({ reason }),
    }), 'Record voided. It remains in the audit trail.');
  }

  async function loadAudit(entryId: string) {
    try {
      const history = await api<{ action: string; old_values: string; reason: string }[]>(`/api/ledger/${entryId}/audit`);
      setAuditByEntry((current) => ({ ...current, [entryId]: history }));
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to load audit history.');
    }
  }

  async function submitMember(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const request = { name: memberForm.name, phone: memberForm.phone, joined_date: memberForm.joined_date };
    await runAction(() => api(memberForm.id ? `/api/members/${memberForm.id}` : '/api/members', {
      method: memberForm.id ? 'PUT' : 'POST', body: JSON.stringify(request),
    }), memberForm.id ? 'Member updated.' : 'Member added.');
    setMemberForm({ id: '', name: '', phone: '', joined_date: new Date().toISOString().slice(0, 10) });
  }

  async function saveRules(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await runAction(() => api('/api/rules', { method: 'PUT', body: JSON.stringify(ruleForm) }), 'Contribution rules saved.');
  }

  function openMember(memberId: string) {
    setSelectedMemberId(memberId);
    setTab('LEDGER');
  }

  function openAccounting(section: string) {
    setAccountSection(section);
    setTab('ACCOUNTING');
  }

  const members = state?.members ?? [];
  const entries = state?.ledger ?? [];
  const evidenceById = useMemo(() => new Map((state?.evidence ?? []).map((item) => [item.id, item])), [state]);
  const selectedMember = dashboard?.members.find((member) => member.id === selectedMemberId)
    ?? members.find((member) => member.id === selectedMemberId);
  const memberEntries = entries.filter((entry) => entry.member_id === selectedMemberId);
  const memberMonths = selectedMember ? monthsSince(selectedMember.joined_date, memberEntries) : [];
  const filteredMembers = useMemo(() => {
    const query = search.trim().toLocaleLowerCase();
    return (dashboard?.members ?? []).filter((member) => {
      const matchesQuery = !query || member.name.toLocaleLowerCase().includes(query) || member.phone.includes(query);
      const matchesStatus = statusFilter === 'All' || member.status === statusFilter;
      return matchesQuery && matchesStatus;
    }).sort((left, right) => {
      const comparison = String(left[sortKey] ?? '').localeCompare(String(right[sortKey] ?? ''), undefined, { numeric: true });
      return comparison * (sortDirection === 'asc' ? 1 : -1);
    });
  }, [dashboard, search, statusFilter, sortKey, sortDirection]);

  const visibleEditEntries = entries.filter((entry) => {
    const member = members.find((item) => item.id === entry.member_id);
    const matchesText = !editSearch || `${member?.name ?? ''} ${entry.type} ${entry.note}`.toLowerCase().includes(editSearch.toLowerCase());
    return matchesText && (ledgerMonthFilter === 'all' || entry.period_month === ledgerMonthFilter);
  });

  const donut = dashboard?.segments;
  let dashOffset = 0;
  const donutParts = donut ? [
    { key: 'collected', label: 'Collected', color: 'var(--success)', value: donut.collected },
    { key: 'pending', label: 'Pending', color: 'var(--warning)', value: donut.pending },
    { key: 'owed', label: 'Owed', color: 'var(--danger)', value: donut.owed },
  ].map((part) => {
    const circumference = 2 * Math.PI * 68;
    const length = donut.expected ? circumference * part.value / donut.expected : 0;
    const result = { ...part, circumference, length, offset: dashOffset };
    dashOffset += length;
    return result;
  }) : [];

  const tabs = ['DASHBOARD', 'ACCOUNTING', 'LEDGER'];
  const patternGroups = analytics ? [
    { title: 'Paid on time', items: analytics.member_patterns.on_time_streaks, detail: (item: AnalyticsPattern) => `${item.months ?? 0} month streak` },
    { title: 'Consistently partial', items: analytics.member_patterns.consistently_partial_payers, detail: (item: AnalyticsPattern) => `${item.partial_months ?? 0} partial months` },
    { title: 'Slipping', items: analytics.member_patterns.slipping, detail: (item: AnalyticsPattern) => `${kes(item.previous_average_kes)} → ${kes(item.recent_average_kes)} average` },
    { title: 'Recovered', items: analytics.member_patterns.recovered, detail: (item: AnalyticsPattern) => `Full payment in ${monthLabel(item.latest_month ?? '')}` },
  ] : [];

  return (
    <>
      {!enteredApp ? (
        <main className="landing-shell">
          <header className="landing-topbar">
            <a className="wordmark" href="#home" aria-label="ChamaLedger home">
              <span className="wordmark-mark" aria-hidden="true">C</span><span>ChamaLedger</span>
            </a>
            <span className="environment-label">TREASURER WORKSPACE</span>
          </header>
          <section className="landing-hero">
            <div className="landing-copy">
              <p className="eyebrow">ONE TRUSTED VIEW OF THE CHAMA</p>
              <h1>Know what was paid, what is due, and what needs attention.</h1>
              <p className="landing-lead">ChamaLedger turns M-Pesa evidence and WhatsApp payment claims into a clear treasurer-controlled ledger. It helps a small organization spot arrears, track loans and fines, and keep a defensible record of every decision.</p>
              <div className="landing-actions">
                <button className="primary-button landing-button" type="button" onClick={() => { localStorage.setItem('chama-entered', 'true'); setEnteredApp(true); setTab('DASHBOARD'); if (localStorage.getItem('chama-guide-seen') !== 'true') setShowGuide(true); }}>GET STARTED <span aria-hidden="true">↗</span></button>
                <span className="landing-note">Easily Accesible </span>
              </div>
            </div>
            <aside className="landing-preview" aria-label="ChamaLedger overview preview">
              <div className="preview-heading"><span>THIS MONTH</span><strong>Collection position</strong></div>
              <div className="preview-donut"><span>{kes(dashboard?.segments.expected)}</span><small>expected</small></div>
              <div className="preview-metrics"><div><small>Collected</small><strong>{kes(dashboard?.segments.collected)}</strong></div><div><small>Needs attention</small><strong>{dashboard?.needs_attention.length ?? 0}</strong></div></div>
            </aside>
          </section>
          <section className="landing-problems" aria-label="What ChamaLedger solves">
            <article><span>01</span><h2>Unclear payment status</h2><p>See member balances, months behind and outstanding loan amounts in one view.</p></article>
            <article><span>02</span><h2>Evidence without guesswork</h2><p>Review imported messages and let the treasurer decide what becomes a saved record.</p></article>
            <article><span>03</span><h2>A readable follow-up list</h2><p>Use needs-attention and member history views to act on the biggest gaps first.</p></article>
          </section>
        </main>
      ) : (
    <main className="page-shell app-shell">
      <header className="topbar">
        <a className="wordmark" href="#home" onClick={(event) => { event.preventDefault(); setTab('DASHBOARD'); }} aria-label="ChamaLedger dashboard">
          <span className="wordmark-mark" aria-hidden="true">C</span><span>ChamaLedger</span>
        </a>
        <nav className="main-nav" aria-label="Main navigation">
          {tabs.map((item) => <button key={item} type="button" className={`nav-pill ${tab === item ? 'active' : ''}`} onClick={() => setTab(item)}>{item}</button>)}
        </nav>
        <span className="environment-label">TREASURER WORKSPACE</span>
      </header>

      {(error || notice) && <div className={`app-message ${error ? 'is-error' : ''}`} role={error ? 'alert' : 'status'}>
        <span>{error || notice}</span><button type="button" aria-label="Dismiss message" onClick={() => { setError(''); setNotice(''); }}>×</button>
      </div>}

      {tab === 'DASHBOARD' && <>
        <section className="view-heading">
          <div><p className="eyebrow">TREASURER OVERVIEW</p><h1>Dashboard</h1></div>
          <div className="segmented" aria-label="Dashboard period">
            <button type="button" className={period === 'month' ? 'selected' : ''} onClick={() => setPeriod('month')}>This month</button>
            <button type="button" className={period === 'all' ? 'selected' : ''} onClick={() => setPeriod('all')}>All time</button>
          </div>
        </section>
        <section className="dashboard-grid" aria-label="Contribution overview">
          <article className="panel donut-panel">
            <div className="panel-heading"><div><p className="eyebrow">COLLECTIONS</p><h2>Contribution position</h2></div></div>
            <div className="donut-wrap">
              <svg className="donut-chart" viewBox="0 0 180 180" role="img" aria-label={`Expected ${kes(donut?.expected)}. Collected ${kes(donut?.collected)}, pending ${kes(donut?.pending)}, owed ${kes(donut?.owed)}.`}>
                <circle cx="90" cy="90" r="68" fill="none" stroke="var(--surface-2)" strokeWidth="20" />
                {donutParts.map((part) => <circle key={part.key} cx="90" cy="90" r="68" fill="none" stroke={part.color} strokeWidth="20" strokeDasharray={`${part.length} ${part.circumference - part.length}`} strokeDashoffset={-part.offset} transform="rotate(-90 90 90)" />)}
                <text x="90" y="83" textAnchor="middle" className="donut-caption">TOTAL EXPECTED</text>
                <text x="90" y="105" textAnchor="middle" className="donut-total">{kes(donut?.expected)}</text>
              </svg>
            </div>
            <div className="donut-legend">
              {donutParts.map((part) => <div className="legend-row" key={part.key}>
                <span className="legend-swatch" style={{ backgroundColor: part.color }} />
                <span className="legend-name">{part.label}</span>
                <span className="legend-amount">{kes(part.value)}</span>
                <span className="legend-percent">{donut?.percentages[part.key] ?? 0}%</span>
              </div>)}
            </div>
          </article>
          <section className="kpi-grid" aria-label="Key figures">
            <Kpi label="Total contributed" value={kes(dashboard?.total_contributed)} detail="All time" />
            <Kpi label="Amount owed" value={kes(dashboard?.amount_owed)} detail="Contributions and fines" tone="warning" />
            <Kpi label="Pending this month" value={kes(dashboard?.pending_this_month)} detail="Within grace period" />
            <Kpi label="Loans outstanding" value={kes(dashboard?.loans_outstanding)} detail="Principal recorded" tone="danger" />
          </section>
          <article className="panel attention-panel">
            <div className="panel-heading"><div><p className="eyebrow">FOLLOW-UP</p><h2>Needs attention</h2></div><span className="subtle-count">Top 5</span></div>
            {dashboard?.needs_attention.length ? <div className="attention-list">
              {dashboard.needs_attention.map((member) => <button type="button" className="attention-row" key={member.id} onClick={() => openMember(member.id)}>
                <span><strong>{member.name}</strong><small>{member.months_behind} {member.months_behind === 1 ? 'month' : 'months'} behind</small></span><b>{kes(member.amount_owed)}</b>
              </button>)}
            </div> : <p className="empty-copy">No member balances need follow-up.</p>}
          </article>
          <article className="panel insight-panel">
            <div className="panel-heading"><div><p className="eyebrow">TREASURER NOTES</p><h2>Collection insight</h2></div><button className="quiet-button" type="button" onClick={() => void loadInsight(true)} disabled={insightLoading}>↻ <span>Refresh insight</span></button></div>
            {insight ? <>
              <span className={`insight-source ${insight.ai_source === 'groq' ? 'ai' : ''}`}>{insight.ai_source === 'groq' ? `GROQ · ${insight.ai_model || 'AI model'}` : 'BASIC RULES'}</span>
              <p className="insight-headline">{insight.headline}</p>
              {insight.insights.map((item, index) => <p className={`insight-line severity-${item.severity}`} key={`${index}-${item.text}`}>{item.text}</p>)}
              {insight.suggested_actions.length > 0 && <ul className="action-list">{insight.suggested_actions.map((item) => <li key={item}>{item}</li>)}</ul>}
              <section className="weekly-brief" aria-label="Weekly briefing">
                <h3>Weekly briefing</h3>
                <p><strong>What changed:</strong> {insight.weekly_briefing.what_changed}</p>
                <p><strong>Biggest risk:</strong> {insight.weekly_briefing.biggest_risk}</p>
                <strong>Three actions</strong>
                <ol>{insight.weekly_briefing.actions.map((action) => <li key={action}>{action}</li>)}</ol>
              </section>
              {insight.ai_error && <p className="insight-error">Why the basic fallback is active: {insight.ai_error}</p>}
              <p className="insight-disclaimer">{insight.ai_unavailable && <span className="fallback-tag">AI unavailable, using basic rules</span>} {insight.disclaimer}</p>
            </> : <p className="empty-copy">{insightLoading ? 'Loading insight…' : 'No insight available.'}</p>}
            {insightError && <p className="insight-error" role="status">{insightError}</p>}
          </article>
        </section>
        {analyticsError && <p className="analytics-error" role="status">Analytics unavailable: {analyticsError}</p>}
        {!analytics && analyticsLoading && <div className="panel analytics-loading" role="status">Loading analytics…</div>}
        {analytics && <section className="analytics-grid" aria-label="Chama analytics">
          <article className="panel analytics-card">
            <div className="panel-heading"><div><p className="eyebrow">GROUP HEALTH</p><h2>Health score</h2></div><button className="text-button" type="button" onClick={() => setTab('LEDGER')}>View ledger</button></div>
            <div className="health-score"><strong>{analytics.health_score.score}</strong><span>/ 100</span></div>
            <div className="score-parts">
              <div><span>Collection rate</span><strong>{analytics.health_score.collection_rate_percent}%</strong></div>
              <div><span>Verified by M-Pesa</span><strong>{analytics.health_score.verified_contribution_share_percent}%</strong></div>
              <div><span>Paid on time</span><strong>{analytics.health_score.on_time_payment_rate_percent}%</strong></div>
            </div>
          </article>

          <article className="panel analytics-card">
            <div className="panel-heading"><div><p className="eyebrow">MONTH-END FORECAST</p><h2>Expected collection</h2></div><button className="text-button" type="button" onClick={() => setTab('LEDGER')}>Open ledger</button></div>
            <p className="analytics-total">{kes(analytics.forecast.forecast_kes)} <span>/ {kes(analytics.forecast.target_kes)}</span></p>
            <p className="analytics-subtitle">{analytics.forecast.forecast_percent_of_target}% of target · {kes(analytics.forecast.collected_so_far_kes)} collected so far</p>
            <div className="forecast-members" aria-label="Per-member forecast based on the last six months">
              {analytics.forecast.members.map((member) => <button type="button" className="analytics-row" key={member.member_id} onClick={() => openMember(member.member_id)}>
                <span>{member.member_name}</span><strong>{kes(member.forecast_kes)} <small>of {kes(member.target_kes)}</small></strong>
              </button>)}
            </div>
          </article>

          <article className="panel analytics-card">
            <div className="panel-heading"><div><p className="eyebrow">CASH POSITION</p><h2>Recorded position</h2></div><button className="text-button" type="button" onClick={() => openAccounting('Edit records')}>Review records</button></div>
            <p className="analytics-total">{kes(analytics.cash_position.recorded_position_kes)}</p>
            <p className="analytics-subtitle">Contributions + repayments + fines − loans given. This is not a bank balance.</p>
            <div className="score-parts">
              <div><span>Loans outstanding</span><strong>{kes(analytics.cash_position.loans_outstanding_kes)}</strong></div>
              <div><span>Share of recorded position</span><strong>{analytics.cash_position.loans_outstanding_share_percent == null ? '—' : `${analytics.cash_position.loans_outstanding_share_percent}%`}</strong></div>
            </div>
          </article>

          <article className="panel analytics-card">
            <div className="panel-heading"><div><p className="eyebrow">SIX-MONTH TREND</p><h2>Expected vs collected</h2></div><button className="text-button" type="button" onClick={() => setTab('LEDGER')}>View ledger</button></div>
            <TrendChart trend={analytics.trend} />
            <div className="trend-values">{analytics.trend.map((item) => <div key={item.month}><span>{shortMonth(item.month)}</span><strong>{kes(item.collected_kes)}</strong></div>)}</div>
          </article>

          <article className="panel analytics-card">
            <div className="panel-heading"><div><p className="eyebrow">MEMBER PATTERNS</p><h2>Who needs attention?</h2></div><button className="text-button" type="button" onClick={() => setTab('LEDGER')}>All members</button></div>
            <div className="pattern-groups">
              {patternGroups.map((group) => <div className="pattern-group" key={group.title}>
                <h3>{group.title}</h3>
                {group.items.length ? group.items.map((item) => <button type="button" className="analytics-row" key={item.member_id} onClick={() => openMember(item.member_id)}>
                  <span>{item.member_name}</span><strong>{group.detail(item)}</strong>
                </button>) : <p className="empty-copy">None identified.</p>}
              </div>)}
            </div>
          </article>

          <article className="panel analytics-card">
            <div className="panel-heading"><div><p className="eyebrow">RECONCILIATION</p><h2>Items to review</h2></div><button className="text-button" type="button" onClick={() => openAccounting('Inbox')}>Open inbox</button></div>
            <div className="score-parts reconciliation-parts">
              <div><span>Unreviewed inbox items</span><strong>{analytics.reconciliation.unreviewed_inbox_items}</strong></div>
              <div><span>Unverified ledger entries</span><strong>{analytics.reconciliation.unverified_entries}</strong></div>
              <div><span>WhatsApp claims without matching M-Pesa</span><strong>{analytics.reconciliation.whatsapp_claims_without_mpesa_count}</strong></div>
            </div>
            {analytics.reconciliation.whatsapp_claims_without_mpesa.map((claim) => <button type="button" className="analytics-row" key={claim.item_id} onClick={() => openAccounting('Inbox')}>
              <span>{claim.member_name}</span><strong>Review claim</strong>
            </button>)}
          </article>

          <article className="panel analytics-card">
            <div className="panel-heading"><div><p className="eyebrow">UPCOMING</p><h2>Contribution dates</h2></div><button className="text-button" type="button" onClick={() => openAccounting('Members and rules')}>View rules</button></div>
            <div className="upcoming-dates">
              <div><span>Next due date</span><strong>{shortDate(analytics.upcoming.next_due_date)}</strong><small>{analytics.upcoming.days_until_due} days remaining</small></div>
              <div><span>Grace period ends</span><strong>{shortDate(analytics.upcoming.grace_period_end)}</strong><small>{analytics.upcoming.days_until_grace_end} days remaining</small></div>
            </div>
          </article>
        </section>}
        <section className="assistant-tools" aria-label="Treasurer assistant tools">
          <article className="panel assistant-card">
            <div className="panel-heading"><div><p className="eyebrow">MEETING PREPARATION</p><h2>Meeting brief</h2></div><button className="secondary-button" type="button" disabled={!insight?.meeting_brief} onClick={() => void copyText(insight?.meeting_brief ?? '', 'Meeting brief')}>Copy brief</button></div>
            <pre className="meeting-brief">{insight?.meeting_brief ?? 'Preparing a summary from computed facts…'}</pre>
            <p className="field-note">Computed from recorded facts. Recorded position is not a bank balance.</p>
          </article>

          <article className="panel assistant-card">
            <div className="panel-heading"><div><p className="eyebrow">COMPUTED FACTS ONLY</p><h2>Ask ChamaLedger</h2></div></div>
            <p className="analytics-subtitle">Answers use the ledger and computed analytics only; questions not covered by those facts are identified. Maximum 500 characters, 8 questions per minute.</p>
            <form className="ask-form" onSubmit={(event) => void askChama(event)}>
              <label htmlFor="chama-question">Your question</label>
              <textarea id="chama-question" rows={3} maxLength={500} value={askQuestion} onChange={(event) => setAskQuestion(event.target.value)} placeholder="What changed in collections this month?" />
              <div className="ask-submit"><small>{askQuestion.length}/500</small><button className="primary-button" type="submit" disabled={askLoading || !askQuestion.trim()}>{askLoading ? 'THINKING…' : 'ASK'}</button></div>
            </form>
            {askError && <p className="insight-error" role="alert">{askError}</p>}
            {askAnswer && <div className={`ask-answer ${askAnswer.covered ? '' : 'not-covered'}`} role="status">
              <p>{askAnswer.answer}</p>
              {askAnswer.ai_unavailable && <small>Groq is unavailable; no unsupported answer was generated.</small>}
            </div>}
          </article>

          <article className="panel assistant-card reminders-card">
            <div className="panel-heading"><div><p className="eyebrow">TREASURER-SENT ONLY</p><h2>Payment reminders</h2></div></div>
            <div className="reminder-preferences">
              <label>Language<select value={reminderLanguage} onChange={(event) => {
                const language = event.target.value as 'en' | 'sw';
                setReminderLanguage(language);
                setReminderTexts({});
                void loadReminders(language, reminderTone);
              }}><option value="en">English</option><option value="sw">Kiswahili</option></select></label>
              <label>Tone<select value={reminderTone} onChange={(event) => {
                const tone = event.target.value as 'friendly' | 'firm';
                setReminderTone(tone);
                setReminderTexts({});
                void loadReminders(reminderLanguage, tone);
              }}><option value="friendly">Friendly</option><option value="firm">Firm</option></select></label>
            </div>
            <p className="field-note">These are drafts only. Review and send each message yourself; ChamaLedger never sends reminders.</p>
            {reminderError && <p className="insight-error" role="alert">{reminderError}</p>}
            {!reminders.length && <p className="empty-copy">No members currently have an outstanding contribution balance.</p>}
            <div className="reminder-list">
              {reminders.map((reminder) => {
                const draft = reminderTexts[reminder.member_id] ?? reminder.draft;
                const url = whatsAppUrl(reminder.phone, draft);
                return <section className="reminder-item" key={reminder.member_id}>
                  <div className="reminder-heading"><div><strong>{reminder.member_name}</strong><small>{reminder.amount_text} · {reminder.months.join(', ')}</small></div></div>
                  <label className="sr-only" htmlFor={`reminder-${reminder.member_id}`}>Edit reminder for {reminder.member_name}</label>
                  <textarea id={`reminder-${reminder.member_id}`} rows={4} readOnly={!editingReminders[reminder.member_id]} value={draft} onChange={(event) => setReminderTexts((current) => ({ ...current, [reminder.member_id]: event.target.value }))} />
                  <div className="reminder-actions">
                    <button className="secondary-button" type="button" onClick={() => setEditingReminders((current) => ({ ...current, [reminder.member_id]: !current[reminder.member_id] }))}>{editingReminders[reminder.member_id] ? 'Done' : 'Edit'}</button>
                    <button className="secondary-button" type="button" disabled={reminderBusyId === reminder.member_id} onClick={() => void rewordReminder(reminder)}>{reminderBusyId === reminder.member_id ? 'Rewording…' : 'Reword with Groq'}</button>
                    <button className="secondary-button" type="button" onClick={() => void copyText(draft, 'Reminder')}>Copy</button>
                    {url ? <a className="secondary-button" href={url} target="_blank" rel="noreferrer">Open in WhatsApp</a> : <button className="secondary-button" type="button" disabled>Phone unavailable</button>}
                  </div>
                </section>;
              })}
            </div>
          </article>
        </section>
      </>}

      {tab === 'ACCOUNTING' && <>
        <section className="view-heading"><div><p className="eyebrow">TREASURER WORKSPACE</p><h1>Accounting</h1></div>
          <div className="segmented account-segment" aria-label="Accounting sections">{['Inbox', 'Add payment', 'Edit records', 'Members and rules'].map((section) => <button key={section} type="button" className={accountSection === section ? 'selected' : ''} onClick={() => setAccountSection(section)}>{section}</button>)}</div>
        </section>

        {accountSection === 'Inbox' && <section className="account-layout">
          <form className="panel import-form" onSubmit={importMessage}>
            <div className="panel-heading"><div><p className="eyebrow">NEW EVIDENCE</p><h2>Import a message</h2></div></div>
            <label>Source<select value={source} onChange={(event) => setSource(event.target.value as 'mpesa' | 'whatsapp')}><option value="mpesa">M-Pesa message</option><option value="whatsapp">WhatsApp note</option></select></label>
            <label>Message<textarea rows={5} value={rawText} onChange={(event) => setRawText(event.target.value)} placeholder={source === 'mpesa' ? 'Paste the received-payment message…' : 'Paste the WhatsApp payment claim…'} required /></label>
            <p className="field-note">Parsed details are evidence only. Nothing is recorded until you save it.</p>
            <button className="primary-button" type="submit" disabled={busy || !rawText.trim()}>ADD TO INBOX <span aria-hidden="true">↗</span></button>
          </form>
          <section className="inbox-column" aria-label="Unreviewed inbox items">
            <div className="list-heading"><div><p className="eyebrow">UNREVIEWED</p><h2>Inbox <span className="count-badge">{state?.inbox.length ?? 0}</span></h2></div><button className="text-button" type="button" onClick={() => void runAction(() => api('/api/sample-data', { method: 'POST' }), 'Synthetic sample data loaded.')}>Load sample data</button></div>
            {!state?.inbox.length && <div className="panel empty-state">No unreviewed items. Import a payment message to begin.</div>}
            {(state?.inbox ?? []).map((item) => {
              const draft = inboxDrafts[item.id];
              const possibleMatches = item.possible_matches.map((id) => state?.evidence.find((evidence) => evidence.id === id)).filter((match): match is Evidence => Boolean(match));
              const reviewedUncertainFields = item.confidence >= 0.75
                || Boolean(draft?.reviewedAmount && draft.reviewedDate && draft.reviewedMember);
              const canSave = Boolean(draft?.amount_kes && Number(draft.amount_kes) > 0 && draft.date && draft.member_id && draft.period_month && reviewedUncertainFields);
              return <article className="panel inbox-card" key={item.id}>
                <div className="inbox-card-top"><span className={`source-tag source-${item.source}`}>{item.source === 'mpesa' ? 'M-PESA' : 'WHATSAPP'}</span><time>{shortDate(item.created_at.slice(0, 10))}</time></div>
                <pre className="raw-message">{item.raw_text}</pre>
                <div className="form-grid">
                  <label>Member<select value={draft?.member_id ?? ''} onChange={(event) => updateInboxDraft(item.id, 'member_id', event.target.value)}><option value="">Choose member</option>{members.map((member) => <option key={member.id} value={member.id}>{member.name}</option>)}</select></label>
                  <label>Amount (KES)<input type="number" min="1" step="0.01" value={draft?.amount_kes ?? ''} onChange={(event) => updateInboxDraft(item.id, 'amount_kes', event.target.value)} /></label>
                  <label>Payment date<input type="date" value={draft?.date ?? ''} onChange={(event) => updateInboxDraft(item.id, 'date', event.target.value)} /></label>
                  <label>Type<select value={draft?.type ?? 'Contribution'} onChange={(event) => updateInboxDraft(item.id, 'type', event.target.value)}>{ENTRY_TYPES.map((type) => <option key={type}>{type}</option>)}</select></label>
                  <label>Month it counts for<input type="month" value={draft?.period_month ?? ''} onChange={(event) => updateInboxDraft(item.id, 'period_month', event.target.value)} /></label>
                  <label className="wide-field">Treasurer note<input value={draft?.note ?? ''} onChange={(event) => updateInboxDraft(item.id, 'note', event.target.value)} placeholder="Optional note" /></label>
                </div>
                {possibleMatches.length > 0 && <div className="possible-match"><strong>Possible match</strong>{possibleMatches.map((match) => <label className="match-option" key={match.id}><input type="checkbox" checked={draft?.linkedEvidence.includes(match.id) ?? false} onChange={(event) => setInboxDrafts((current) => ({ ...current, [item.id]: { ...current[item.id], linkedEvidence: event.target.checked ? [...current[item.id].linkedEvidence, match.id] : current[item.id].linkedEvidence.filter((id) => id !== match.id) } }))} /> Link M-Pesa item · {kes(match.parsed_amount)} · {shortDate(match.parsed_date)}</label>)}</div>}
                <div className="card-actions"><button className="primary-button" type="button" disabled={!canSave || busy} onClick={() => void saveInboxItem(item)}>SAVE TO LEDGER</button><button className="secondary-button" type="button" disabled={busy} onClick={() => void runAction(() => api(`/api/inbox/${item.id}/ignore`, { method: 'POST' }), 'Inbox item ignored.')}>Ignore</button></div>
              </article>;
            })}
          </section>
        </section>}

        {accountSection === 'Add payment' && <section className="panel form-panel">
          <div className="panel-heading"><div><p className="eyebrow">TREASURER ENTERED</p><h2>Add payment</h2></div></div>
          <form onSubmit={submitPayment} className="form-grid">
            <label>Member<select required value={paymentForm.member_id} onChange={(event) => setPaymentForm({ ...paymentForm, member_id: event.target.value })}><option value="">Choose member</option>{members.map((member) => <option key={member.id} value={member.id}>{member.name}</option>)}</select></label>
            <label>Type<select value={paymentForm.type} onChange={(event) => setPaymentForm({ ...paymentForm, type: event.target.value })}>{ENTRY_TYPES.map((type) => <option key={type}>{type}</option>)}</select></label>
            <label>Amount (KES)<input type="number" min="1" step="0.01" required value={paymentForm.amount_kes} onChange={(event) => setPaymentForm({ ...paymentForm, amount_kes: event.target.value })} /></label>
            <label>Date<input type="date" required value={paymentForm.date} onChange={(event) => setPaymentForm({ ...paymentForm, date: event.target.value })} /></label>
            <label>Month it counts for<input type="month" required value={paymentForm.period_month} onChange={(event) => setPaymentForm({ ...paymentForm, period_month: event.target.value })} /></label>
            <label>Method<select value={paymentForm.method} onChange={(event) => setPaymentForm({ ...paymentForm, method: event.target.value })}><option value="cash">Cash</option><option value="other">Other</option></select></label>
            <label className="wide-field">Note<input value={paymentForm.note} onChange={(event) => setPaymentForm({ ...paymentForm, note: event.target.value })} /></label>
            <div className="wide-field"><button className="primary-button" type="submit" disabled={busy}>RECORD PAYMENT</button></div>
          </form>
        </section>}

        {accountSection === 'Edit records' && <section className="edit-records">
          <div className="list-toolbar"><label className="search-field">Search records<input type="search" value={editSearch} onChange={(event) => setEditSearch(event.target.value)} placeholder="Member, type, note" /></label><label>Month<select value={ledgerMonthFilter} onChange={(event) => setLedgerMonthFilter(event.target.value)}><option value="all">All months</option>{Array.from(new Set(entries.map((entry) => entry.period_month))).sort().reverse().map((month) => <option key={month} value={month}>{monthLabel(month)}</option>)}</select></label></div>
          {visibleEditEntries.map((entry) => {
            const draft = entryDrafts[entry.id];
            const member = members.find((item) => item.id === entry.member_id);
            return <article id={`edit-${entry.id}`} className={`panel edit-card ${entry.is_voided ? 'voided-record' : ''}`} key={entry.id}>
              <div className="edit-card-head"><div><strong>{member?.name ?? 'Unknown member'}</strong><small>{shortDate(entry.date)} · {entry.method.toUpperCase()} {entry.edited ? <span className="edited-tag">Edited</span> : null} {entry.is_voided ? <span className="void-tag">Voided</span> : null}</small></div><b>{kes(entry.amount_kes)}</b></div>
              {!entry.is_voided && <div className="form-grid">
                <label>Amount<input type="number" min="0.01" step="0.01" value={draft?.amount_kes ?? ''} onChange={(event) => setEntryDrafts((current) => ({ ...current, [entry.id]: { ...current[entry.id], amount_kes: event.target.value } }))} /></label>
                <label>Type<select value={draft?.type ?? entry.type} onChange={(event) => setEntryDrafts((current) => ({ ...current, [entry.id]: { ...current[entry.id], type: event.target.value } }))}>{ENTRY_TYPES.map((type) => <option key={type}>{type}</option>)}</select></label>
                <label>Member<select value={draft?.member_id ?? entry.member_id} onChange={(event) => setEntryDrafts((current) => ({ ...current, [entry.id]: { ...current[entry.id], member_id: event.target.value } }))}>{members.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
                <label>Date<input type="date" value={draft?.date ?? entry.date} onChange={(event) => setEntryDrafts((current) => ({ ...current, [entry.id]: { ...current[entry.id], date: event.target.value } }))} /></label>
                <label className="wide-field">Note<input value={draft?.note ?? ''} onChange={(event) => setEntryDrafts((current) => ({ ...current, [entry.id]: { ...current[entry.id], note: event.target.value } }))} /></label>
                <div className="record-actions wide-field"><button className="secondary-button" type="button" disabled={busy} onClick={() => void editEntry(entry)}>Save edits</button><label className="void-reason">Void reason<input value={voidReasons[entry.id] ?? ''} onChange={(event) => setVoidReasons((current) => ({ ...current, [entry.id]: event.target.value }))} placeholder="Required to void" /></label><button className="danger-button" type="button" disabled={busy || !voidReasons[entry.id]?.trim()} onClick={() => void voidEntry(entry)}>Void</button></div>
              </div>}
              <details className="audit-details" onToggle={(event) => { if ((event.currentTarget as HTMLDetailsElement).open && !auditByEntry[entry.id]) void loadAudit(entry.id); }}><summary>Audit trail</summary>{auditByEntry[entry.id]?.length ? auditByEntry[entry.id].map((audit, index) => <p key={`${audit.action}-${index}`}><strong>{audit.action}</strong>{audit.reason ? ` · ${audit.reason}` : ''}<pre>{audit.old_values}</pre></p>) : <p>No prior edits.</p>}</details>
            </article>;
          })}
        </section>}

        {accountSection === 'Members and rules' && <section className="settings-grid">
          <article className="panel form-panel"><div className="panel-heading"><div><p className="eyebrow">MEMBERS</p><h2>{memberForm.id ? 'Edit member' : 'Add member'}</h2></div></div>
            <form className="form-grid" onSubmit={submitMember}><label>Name<input required value={memberForm.name} onChange={(event) => setMemberForm({ ...memberForm, name: event.target.value })} /></label><label>Phone<input value={memberForm.phone} onChange={(event) => setMemberForm({ ...memberForm, phone: event.target.value })} /></label><label>Joined date<input type="date" value={memberForm.joined_date} onChange={(event) => setMemberForm({ ...memberForm, joined_date: event.target.value })} /></label><div className="wide-field settings-actions"><button className="primary-button" type="submit" disabled={busy}>{memberForm.id ? 'SAVE MEMBER' : 'ADD MEMBER'}</button>{memberForm.id && <button className="secondary-button" type="button" onClick={() => setMemberForm({ id: '', name: '', phone: '', joined_date: new Date().toISOString().slice(0, 10) })}>Cancel</button>}</div></form>
            <div className="member-list">{members.map((member) => <div className="member-list-row" key={member.id}><span><strong>{member.name}</strong><small>{member.phone || 'No phone'} · Joined {shortDate(member.joined_date)}</small></span><button className="quiet-button" type="button" onClick={() => setMemberForm({ id: member.id, name: member.name, phone: member.phone, joined_date: member.joined_date })}>Edit</button></div>)}</div>
          </article>
          <article className="panel form-panel"><div className="panel-heading"><div><p className="eyebrow">CONTRIBUTION RULES</p><h2>Monthly settings</h2></div></div>
            <form className="form-grid" onSubmit={saveRules}><label>Monthly contribution<input type="number" min="0" step="1" value={ruleForm.monthly_contribution} onChange={(event) => setRuleForm({ ...ruleForm, monthly_contribution: Number(event.target.value) })} /></label><label>Due day<input type="number" min="1" max="28" value={ruleForm.due_day} onChange={(event) => setRuleForm({ ...ruleForm, due_day: Number(event.target.value) })} /></label><label>Grace days<input type="number" min="0" value={ruleForm.grace_days} onChange={(event) => setRuleForm({ ...ruleForm, grace_days: Number(event.target.value) })} /></label><label>Fine amount<input type="number" min="0" step="1" value={ruleForm.fine_amount} onChange={(event) => setRuleForm({ ...ruleForm, fine_amount: Number(event.target.value) })} /></label><div className="wide-field"><button className="primary-button" type="submit" disabled={busy}>SAVE RULES</button></div></form>
          </article>
        </section>}
      </>}

      {tab === 'LEDGER' && <>
        <section className="view-heading"><div><p className="eyebrow">SAVED RECORDS</p><h1>{selectedMember ? 'Member history' : 'Ledger'}</h1></div>
          {selectedMember && <button type="button" className="secondary-button" onClick={() => setSelectedMemberId('')}>← Back to ledger</button>}
        </section>
        {selectedMember ? <MemberHistory member={selectedMember} entries={memberEntries} months={memberMonths} evidenceById={evidenceById} rules={state?.rules ?? { monthly_contribution: 2000, due_day: 5, grace_days: 5, fine_amount: 500 }} onEdit={(id) => { setAccountSection('Edit records'); setTab('ACCOUNTING'); setTimeout(() => document.getElementById(`edit-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 50); }} /> : <>
          <div className="ledger-toolbar"><label className="search-field">Search members<input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Name or phone" /></label><div className="filter-chips" aria-label="Member status filter">{['All', 'Behind', 'Up to date', 'Loan outstanding'].map((filter) => <button type="button" key={filter} className={statusFilter === filter ? 'active' : ''} onClick={() => setStatusFilter(filter)}>{filter}</button>)}</div></div>
          <section className="ledger-table-wrap" aria-label="Member ledger">
            <table className="ledger-table"><thead><tr>{([
              ['name', 'Name'], ['total_contributed', 'Total contributed'], ['amount_owed', 'Amount owed'], ['months_behind', 'Months behind'], ['loan_balance', 'Loan balance'], ['last_payment_date', 'Last payment date'], ['verified_percent', '% verified'], ['status', 'Status'],
            ] as [keyof Member, string][]).map(([key, label]) => <th key={key}><button type="button" onClick={() => { setSortDirection(sortKey === key && sortDirection === 'desc' ? 'asc' : 'desc'); setSortKey(key); }}>{label}{sortKey === key ? (sortDirection === 'desc' ? ' ↓' : ' ↑') : ''}</button></th>)}</tr></thead>
              <tbody>{filteredMembers.map((member) => <tr key={member.id}><td data-label="Name"><button className="member-link" type="button" onClick={() => openMember(member.id)}>{member.name}</button><small>{member.phone}</small></td><td data-label="Total contributed">{kes(member.total_contributed)}</td><td data-label="Amount owed">{kes(member.amount_owed)}</td><td data-label="Months behind">{member.months_behind}</td><td data-label="Loan balance">{kes(member.loan_balance)}</td><td data-label="Last payment">{shortDate(member.last_payment_date)}</td><td data-label="Verified by M-Pesa">{member.verified_count} of {member.payment_count} · {member.verified_percent}%</td><td data-label="Status"><span className={`status-chip ${statusClass(member.status)}`}>{member.status}</span></td></tr>)}</tbody>
            </table>
            {!filteredMembers.length && <div className="empty-state">No members match these filters.</div>}
          </section>
        </>}
      </>}

      <footer className="page-footer">CHAMALEDGER <span>·</span> TREASURER CONTROLLED RECORDS</footer>
      <nav className="mobile-nav" aria-label="Main navigation">{tabs.map((item) => <button key={item} type="button" className={tab === item ? 'active' : ''} onClick={() => setTab(item)}>{item}</button>)}</nav>
    </main>
      )}

      {showGuide && enteredApp && (
        <div className="guide-backdrop" role="dialog" aria-modal="true" aria-label="ChamaLedger navigation guide">
          <section className="guide-card">
            <div className="guide-progress"><span>QUICK START</span><span>{guideStep + 1} of 3</span></div>
            {guideStep === 0 && <><span className="guide-number">01</span><h2>Start with the Dashboard</h2><p>Check collections, amounts owed, outstanding loans and the members who need attention.</p><button className="primary-button guide-action" type="button" onClick={() => { setTab('DASHBOARD'); setGuideStep(1); }}>NEXT: ACCOUNTING</button></>}
            {guideStep === 1 && <><span className="guide-number">02</span><h2>Review evidence in Accounting</h2><p>Import M-Pesa or WhatsApp evidence. You decide the member, amount and type before saving.</p><button className="primary-button guide-action" type="button" onClick={() => { setTab('ACCOUNTING'); setAccountSection('Inbox'); setGuideStep(2); }}>NEXT: LEDGER</button></>}
            {guideStep === 2 && <><span className="guide-number">03</span><h2>Inspect the Ledger</h2><p>Search members, open their history, review evidence and jump to Accounting for edits or voids.</p><button className="primary-button guide-action" type="button" onClick={() => { localStorage.setItem('chama-guide-seen', 'true'); setShowGuide(false); setTab('LEDGER'); }}>FINISH GUIDE</button></>}
            <button className="guide-skip" type="button" onClick={() => { localStorage.setItem('chama-guide-seen', 'true'); setShowGuide(false); }}>Skip guide</button>
          </section>
        </div>
      )}
    </>
  );
}

function Kpi({ label, value, detail, tone = '' }: { label: string; value: string; detail: string; tone?: string }) {
  return <article className={`kpi-card ${tone}`}><p>{label}</p><strong>{value}</strong><small>{detail}</small></article>;
}

function MemberHistory({ member, entries, months, evidenceById, rules, onEdit }: {
  member: Member;
  entries: LedgerEntry[];
  months: string[];
  evidenceById: Map<string, Evidence>;
  rules: Rules;
  onEdit: (id: string) => void;
}) {
  const [monthOpen, setMonthOpen] = useState<Record<string, boolean>>({});
  const [historyOpen, setHistoryOpen] = useState(true);
  const groupedEntries = (month: string) => entries.filter((entry) => (entry.period_month || entry.date.slice(0, 7)) === month);
  return <aside className="history-panel" aria-label={`${member.name} history`}>
    <header className="history-header"><div><p className="eyebrow">MEMBER HISTORY</p><h2>{member.name}</h2><p>{member.phone || 'No phone'} · Joined {shortDate(member.joined_date)}</p></div><span className={`status-chip ${statusClass(member.status)}`}>{member.status}</span></header>
    <div className="history-stats"><Kpi label="Total contributed" value={kes(member.total_contributed)} detail={`${member.verified_count} of ${member.payment_count} payments verified by M-Pesa`} /><Kpi label="Amount owed" value={kes(member.amount_owed)} detail={`${member.months_behind} months behind`} /><Kpi label="Loan balance" value={kes(member.loan_balance)} detail={`${member.verified_percent}% verified by M-Pesa`} /></div>
    <section className="tier-note"><strong>{member.status === 'Up to date' ? 'Consistent contributor' : member.status === 'Loan outstanding' ? 'Loan outstanding' : 'Needs follow-up'}</strong><p>{member.status === 'Up to date' ? 'Recorded contributions cover the expected amount to date.' : `${member.name.split(' ')[0]} has ${member.months_behind} contribution months outstanding based on saved ledger records.`}</p></section>
    <div className="history-months">
      {months.map((month) => {
        const monthEntries = groupedEntries(month);
        const paid = monthEntries.filter((entry) => entry.type === 'Contribution').reduce((total, entry) => total + entry.amount_kes, 0);
        const [year, monthNumber] = month.split('-').map(Number);
        const dueDate = new Date(year, monthNumber - 1, Math.min(rules.due_day, 28) + rules.grace_days);
        const currentMonth = month === new Date().toISOString().slice(0, 7);
        const status = paid >= rules.monthly_contribution ? 'Up to date' : currentMonth && new Date() <= dueDate ? 'Pending' : 'Behind';
        return <section className="history-month" key={month}>
          <button type="button" className="month-toggle" aria-expanded={Boolean(monthOpen[month])} onClick={() => setMonthOpen((current) => ({ ...current, [month]: !current[month] }))}><span><strong>{monthLabel(month)}</strong><small>Paid {kes(paid)} / due {kes(rules.monthly_contribution)}</small></span><span className={`status-chip ${statusClass(status)}`}>{status}</span><span aria-hidden="true">{monthOpen[month] ? '−' : '+'}</span></button>
          {monthOpen[month] && <div className="month-entries">{monthEntries.map((entry) => {
            const linked = entry.evidence_ids.map((id) => evidenceById.get(id)).filter((item): item is Evidence => Boolean(item));
            const trust = linked.some((item) => item.source === 'mpesa') ? 'Verified by M-Pesa' : linked.some((item) => item.source === 'whatsapp') ? 'WhatsApp claim only' : entry.method === 'cash' ? 'Cash, recorded by treasurer' : 'Recorded by treasurer';
            return <article className="history-entry" key={entry.id}>
              <div className="entry-summary"><span>{shortDate(entry.date)} <i className="type-chip">{entry.type}</i></span><strong>{kes(entry.amount_kes)}</strong><button className="text-button edit-link" type="button" onClick={() => onEdit(entry.id)}>Edit in Accounting</button></div>
              <p className="trust-label">{trust}{entry.method === 'cash' && entry.note ? ` · ${entry.note}` : ''}</p>
              <details className="evidence-details"><summary>Evidence ({linked.length})</summary>
                {linked.length ? linked.map((item) => <div className="evidence-block" key={item.id}><pre>{item.raw_text}</pre><dl><div><dt>Source</dt><dd>{item.source === 'mpesa' ? 'M-Pesa' : 'WhatsApp'}</dd></div><div><dt>M-Pesa code</dt><dd>{item.parsed_mpesa_code || '—'}</dd></div><div><dt>Imported</dt><dd>{shortDate(item.created_at.slice(0, 10))}</dd></div><div><dt>Parsed values</dt><dd>{item.parsed_amount == null ? 'No amount parsed' : `${kes(item.parsed_amount)} · ${shortDate(item.parsed_date)}`}{item.suggested_type ? ` · ${item.suggested_type}` : ''}</dd></div><div><dt>Treasurer confirmed</dt><dd>{kes(entry.amount_kes)} · {shortDate(entry.date)} · {entry.type}</dd></div></dl></div>) : <p>No imported message linked. {entry.note || 'Recorded by treasurer.'}</p>}
              </details>
            </article>;
          })}</div>}
        </section>;
      })}
      {!months.length && <div className="empty-state">No saved ledger history for this member.</div>}
    </div>
    <details className="track-record" open={historyOpen} onToggle={(event) => setHistoryOpen((event.currentTarget as HTMLDetailsElement).open)}><summary>Track record</summary><p>{member.verified_count} of {member.payment_count} payments verified by M-Pesa.</p><p>{member.status === 'Up to date' ? 'Recorded payments are current against the contribution schedule.' : member.status === 'Loan outstanding' ? 'A loan balance remains outstanding in saved records.' : 'Some expected contribution months are not covered by saved ledger entries.'}</p></details>
  </aside>;
}

export default App;