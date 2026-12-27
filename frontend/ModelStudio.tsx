import { useState } from 'react';
import './modelStudio.css';

const tiers = ['local', 'free', 'paid'] as const;
type Tier = typeof tiers[number];
type Route = Tier | 'auto';
type Status = { providers: Record<Tier, string | null>; reserved_5h: number; reserved_7d: number; limit_5h: number; limit_7d: number; observability: string; prompt_canary_percent?: number };
type Result = { mode: string; selected: Tier | null; model: string | null; prompt_version?: string; answer: string; attempts: {tier: Tier; status: string; ms: number}[]; routing_metrics?: { tiers_checked: number; generation_attempts: number }; reserved_usd_micros: number };

const labels = { local: 'Local SLM', free: 'Free hosted', paid: 'Paid hosted' };
const errorLabels: Record<string, string> = {
  simulated_success: 'Simulated response', simulated_unavailable: 'Simulated outage', remote_not_allowed: 'Cloud not allowed',
  paid_not_allowed: 'Paid not allowed', local_endpoint_rejected: 'Local endpoint must use loopback', not_configured: 'Provider not configured', provider_unavailable: 'Provider unavailable',
  budget_exhausted: 'Budget limit reached', ledger_unavailable: 'Budget ledger unavailable', duplicate_paid_run: 'Paid run already reserved',
  response_truncated: 'Response cut off', answered: 'Answered',
};
const money = (micros: number) => '$' + (micros / 1e6).toFixed(6).replace(/(\.\d{2,}?)0+$/, '$1');

function runId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const h = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
  return [h.slice(0,8),h.slice(8,12),h.slice(12,16),h.slice(16,20),h.slice(20)].join('-');
}

function pilotSession() {
  const id = runId();
  try {
    const key = 'kalki.model-studio.prompt-pilot.v1';
    const stored = sessionStorage.getItem(key);
    if (stored && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(stored)) return stored;
    sessionStorage.setItem(key, id);
  } catch { /* A view-local session still works. */ }
  return id;
}

export function ModelStudio({
  token: sharedToken,
  onTokenChange,
}: {
  token?: string;
  onTokenChange?: (value: string) => void;
} = {}) {
  const [pilot, setPilot] = useState<string | null>(null);
  const [localToken, setLocalToken] = useState('');
  const token = sharedToken ?? localToken;
  const setToken = (value: string) => {
    if (onTokenChange) onTokenChange(value);
    else setLocalToken(value);
  };
  const [prompt, setPrompt] = useState('Explain why idempotency matters in a retry system.');
  const [mode, setMode] = useState<'simulate' | 'live'>('simulate');
  const [route, setRoute] = useState<Route>('auto');
  const [remote, setRemote] = useState(false);
  const [paid, setPaid] = useState(false);
  const [offline, setOffline] = useState<Tier[]>([]);
  const [status, setStatus] = useState<Status | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function api(path: string, body?: object) {
    const reply = await fetch('/api/v1/model-studio/' + path, {
      method: body ? 'POST' : 'GET', cache: 'no-store',
      headers: { Authorization: 'Bearer ' + token.trim(), ...(body ? {'Content-Type': 'application/json'} : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!reply.ok) {
      if ([401,403].includes(reply.status)) throw new Error('Check your sandbox token.');
      if (reply.status === 503) throw new Error('Set SANDBOX_BEARER_TOKEN on the server before connecting.');
      throw new Error('Model Studio request failed (' + reply.status + '). Check the server and try again.');
    }
    return reply.json();
  }

  async function act(submit: boolean) {
    setBusy(true); setError('');
    if (submit) setResult(null); else setStatus(null);
    try {
      if (submit) {
        setResult(await api('run', { run_id: runId(), mode, route, prompt, allow_remote: remote,
          allow_paid: remote && paid, ...(pilot ? { pilot_session_id: pilot } : {}), simulate_unavailable: mode === 'simulate' ? offline : [] }));
        try { setStatus(await api('status')); } catch { setStatus(null); }
      } else {
        setStatus(await api('status'));
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not connect to Model Studio.');
    } finally {
      setBusy(false);
      if (submit && mode === 'live') { setRemote(false); setPaid(false); }
    }
  }

  return <main className="ks">
    <header className="ks-hero ks-hero-compact">
      <div>
        <p className="ks-kicker">KALKI / MCP CHAOS SANDBOX</p>
        <h1>Model Studio</h1>
        <p>See which model answered, why the others were skipped, and what budget was reserved.</p>
      </div>
      <div className="ks-path" aria-label="Default routing order">
        {tiers.map(tier => <span key={tier} className={result?.selected === tier ? 'ks-picked' : ''}>{labels[tier]}</span>)}
      </div>
    </header>
    <div className="ks-layout">
      <section className="ks-card" aria-labelledby="ks-run">
        <h2 id="ks-run">Run a test</h2>
        <form onSubmit={e => {e.preventDefault(); if (!busy && token.trim() && prompt.trim()) void act(true);}}>
          <fieldset disabled={busy} className="ks-fields">
            <label>Sandbox token<input type="password" autoComplete="off" value={token} onChange={e => {setToken(e.target.value); setStatus(null); setResult(null);}} /></label>
            <div className="ks-form-row">
              <label>Mode<select value={mode} onChange={e => {setMode(e.target.value as typeof mode); setRemote(false); setPaid(false);}}><option value="simulate">Simulation (no model calls)</option><option value="live">Live providers</option></select></label>
              <label>Route<select value={route} onChange={e => {setRoute(e.target.value as Route); setPilot(null);}}><option value="auto">Auto (lowest-cost first)</option>{tiers.map(t => <option key={t} value={t}>{labels[t]}</option>)}</select></label>
            </div>
            {route === 'local' && <label className="ks-check"><input type="checkbox" checked={!!pilot}
              onChange={e => {setPilot(e.target.checked ? pilotSession() : null); setRemote(false); setPaid(false);}} />
              Join the local-only prompt pilot (use non-sensitive test prompts)</label>}
            <label>Prompt<textarea maxLength={2048} rows={3} value={prompt} onChange={e => setPrompt(e.target.value)} /></label>
            {mode === 'simulate' ? (
              <div className="ks-option-grid">
                <fieldset className="ks-options"><legend>Simulate an outage</legend>{tiers.map(t => <label key={t}><input type="checkbox" checked={offline.includes(t)} onChange={e => setOffline(e.target.checked ? [...offline, t] : offline.filter(x => x !== t))} /> {labels[t]}</label>)}</fieldset>
                <div className="ks-options">
                  <p className="ks-options-title">Consent</p>
                  <label><input type="checkbox" checked={remote} disabled={!!pilot} onChange={e => {setRemote(e.target.checked); if (!e.target.checked) setPaid(false);}} /> Simulate consent for hosted providers</label>
                  <label><input type="checkbox" disabled={!remote} checked={paid} onChange={e => setPaid(e.target.checked)} /> Simulate consent for a paid call</label>
                </div>
              </div>
            ) : (
              <div className="ks-options">
                <p className="ks-options-title">Live consent</p>
                <label><input type="checkbox" checked={remote} disabled={!!pilot} onChange={e => {setRemote(e.target.checked); if (!e.target.checked) setPaid(false);}} /> Allow sending this prompt to a hosted provider</label>
                <label><input type="checkbox" disabled={!remote} checked={paid} onChange={e => setPaid(e.target.checked)} /> Allow a paid call if budget permits</label>
              </div>
            )}
            <div className="ks-actions"><button type="submit" disabled={!token.trim() || !prompt.trim()}>{mode === 'simulate' ? 'Run simulation' : 'Run live'}</button>
              <button type="button" className="ks-secondary" disabled={!token.trim()} onClick={() => void act(false)}>Check providers &amp; budget</button></div>
          </fieldset>
        </form>
        {busy && <p role="status">Running…</p>}{error && <p role="alert" className="ks-error">{error}</p>}
      </section>
      <aside className="ks-card" aria-labelledby="ks-budget"><h2 id="ks-budget">Providers &amp; budget</h2>
        {status ? <><ul className="ks-providers">{tiers.map(t => <li key={t}><b>{labels[t]}</b><span>{status.providers[t] || 'Not configured'}</span></li>)}</ul>
          <dl><dt>Rolling 5 hours</dt><dd>{money(status.reserved_5h)} / {money(status.limit_5h)}</dd><dt>Rolling 7 days</dt><dd>{money(status.reserved_7d)} / {money(status.limit_7d)}</dd><dt>Local prompt pilot weight</dt><dd>{status.prompt_canary_percent ?? 0}%</dd><dt>Metadata tracing</dt><dd>{status.observability}</dd></dl>
          <p className="ks-note">Reserved amounts are for admission control, not a provider bill.</p></> : <p className="ks-empty-hint">Enter your sandbox token to check configured models and spending limits. Nothing is sent to a model in simulation mode.</p>}
      </aside>
    </div>
    {result && <section className="ks-card ks-results" aria-live="polite" aria-labelledby="ks-result">
      <p className="ks-kicker">{result.mode === 'simulate' ? 'SIMULATION' : 'LIVE RUN'}</p>
      <h2 id="ks-result">{result.selected ? labels[result.selected] + ' · ' + result.model : 'No model answered'}</h2>
      {result.prompt_version && <p>Assigned prompt: <code>{result.prompt_version}</code></p>}
      <ol>{result.attempts.map(t => <li key={t.tier}><b>{labels[t.tier]}</b> {errorLabels[t.status] || t.status} <span>{t.ms} ms</span></li>)}</ol>
      {result.answer && <>
        <p className="ks-note">Answer not independently verified.</p>
        <p className="ks-answer">{result.answer}</p>
      </>}
      {result.routing_metrics && <p className="ks-note">Tiers checked: {result.routing_metrics.tiers_checked} · Model attempts started: {result.routing_metrics.generation_attempts}</p>}
      <p className="ks-note">New reservation for this request: {money(result.reserved_usd_micros)}</p>
    </section>}
  </main>;
}
