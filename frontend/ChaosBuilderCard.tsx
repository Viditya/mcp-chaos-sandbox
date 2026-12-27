import { ChaosRunPanel } from "./ChaosRunPanel";
import { useChaosStream } from "./useChaosStream";

export function ChaosBuilderCard({
  apiBasePath,
  token,
  onTokenChange,
}: {
  apiBasePath: string;
  token?: string;
  onTokenChange?: (value: string) => void;
}) {
  const { events, status, start } = useChaosStream(apiBasePath, "monitor-demo");
  const labels = {
    idle: "Not run",
    playing: "Playing sample events",
    complete: "Sample stream complete",
    interrupted: "Stream interrupted. Sample playback did not complete.",
  };
  return (
    <main className="ks">
      <header className="ks-hero ks-hero-compact">
        <div>
          <p className="ks-kicker">KALKI / SYNTHETIC VERIFICATION</p>
          <h1>Chaos Monitor</h1>
          <p>Inspect durable synthetic run receipts separately from scripted sample playback.</p>
        </div>
      </header>
      <div className="ks-stack">
        <ChaosRunPanel apiBasePath={apiBasePath} token={token} onTokenChange={onTokenChange} />
        <section className="ks-card" aria-labelledby="scripted-playback-title">
          <h2 id="scripted-playback-title">Scripted playback</h2>
          <p className="ks-note">
            Plays four scripted events. This does not call MCP, execute a durable run,
            verify GitHub identity, or measure recovery.
          </p>
          <div className="ks-actions" style={{ marginTop: 12 }}>
            <button type="button" onClick={start} disabled={status === "playing"}>
              Play sample telemetry
            </button>
          </div>
          <p
            className="ks-status-box"
            data-tone={status === "interrupted" ? "warn" : "neutral"}
            role="status"
          >
            {labels[status]} · {events.length} sample events received
          </p>
          <div className="ks-table-wrap">
            <table className="ks-table">
              <thead>
                <tr>
                  <th>Sample</th>
                  <th>Scenario</th>
                  <th>Strategy</th>
                  <th>Simulated HTTP</th>
                  <th>Finish reason</th>
                </tr>
              </thead>
              <tbody>
                {events.length === 0 ? (
                  <tr>
                    <td className="ks-table-empty" colSpan={5}>
                      No sample events yet. Click “Play sample telemetry” to run the scripted demo.
                    </td>
                  </tr>
                ) : (
                  events.map((event) => (
                    <tr key={event.call_counter}>
                      <td data-label="Sample">{event.call_counter}</td>
                      <td data-label="Scenario">{event.fault_category}</td>
                      <td data-label="Strategy">{event.strategy}</td>
                      <td data-label="Simulated HTTP">
                        <span
                          className="ks-http-badge"
                          data-status={event.http_status >= 400 ? "error" : "ok"}
                        >
                          {event.http_status}
                        </span>
                      </td>
                      <td data-label="Finish reason">{event.finish_reason}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </main>
  );
}
