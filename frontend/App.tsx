import React, { useEffect, useState } from 'react';
import { ChaosBuilderCard } from './ChaosBuilderCard';
import { ModelStudio } from './ModelStudio';
import './modelStudio.css';

type ReadyState = 'checking' | 'ready' | 'unready';

export const App: React.FC = () => {
  const [tab, setTab] = useState<'studio' | 'chaos'>('studio');
  const [token, setToken] = useState('');
  const [ready, setReady] = useState<ReadyState>('checking');

  useEffect(() => {
    let active = true;
    fetch('/ready', { cache: 'no-store' })
      .then((res) => { if (active) setReady(res.ok ? 'ready' : 'unready'); })
      .catch(() => { if (active) setReady('unready'); });
    return () => { active = false; };
  }, []);

  const readyLabel = ready === 'ready' ? 'API ready' : ready === 'unready' ? 'API not ready' : 'Checking API';

  return (
    <div className="ks-shell">
      <header className="ks-topbar">
        <nav aria-label="KALKI workspaces" className="ks-nav">
          <button type="button" aria-pressed={tab === 'studio'} className={tab === 'studio' ? '' : 'ks-secondary'} onClick={() => setTab('studio')}>Model Studio</button>
          <button type="button" aria-pressed={tab === 'chaos'} className={tab === 'chaos' ? '' : 'ks-secondary'} onClick={() => setTab('chaos')}>Chaos Monitor</button>
        </nav>
        <span className="ks-pill" data-state={ready} role="status" aria-live="polite" title="Baseline HTTP readiness (/ready)">
          <span className="ks-pill-dot" aria-hidden="true" />
          {readyLabel}
        </span>
      </header>
      {tab === 'studio'
        ? <ModelStudio token={token} onTokenChange={setToken} />
        : <ChaosBuilderCard apiBasePath="" token={token} onTokenChange={setToken} />}
    </div>
  );
};

export default App;
