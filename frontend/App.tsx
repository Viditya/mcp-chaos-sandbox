import React, { useState } from 'react';
import { ChaosBuilderCard } from './ChaosBuilderCard';
import { ModelStudio } from './ModelStudio';
import './modelStudio.css';

export const App: React.FC = () => {
  const [tab, setTab] = useState<'studio' | 'chaos'>('studio');
  return <>
    <nav aria-label="KALKI workspaces" className="ks ks-actions" style={{paddingTop: 16, paddingBottom: 0}}>
      <button type="button" aria-pressed={tab === 'studio'} className={tab === 'studio' ? '' : 'ks-secondary'} onClick={() => setTab('studio')}>Model Studio</button>
      <button type="button" aria-pressed={tab === 'chaos'} className={tab === 'chaos' ? '' : 'ks-secondary'} onClick={() => setTab('chaos')}>Chaos Monitor</button>
    </nav>
    {tab === 'studio' ? <ModelStudio /> : <div style={{padding: '20px 10px'}}><ChaosBuilderCard apiBasePath="" githubHandle="Viditya" sandboxName="MCP Chaos Sandbox" /></div>}
  </>;
};
export default App;
