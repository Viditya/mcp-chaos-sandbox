import { ChaosRunPanel } from "./ChaosRunPanel";
import { useChaosStream } from "./useChaosStream";

export function ChaosBuilderCard({ apiBasePath }: { apiBasePath: string }) {
  const { events, status, start } = useChaosStream(apiBasePath, "monitor-demo");
  const labels = {
    idle: "Not run",
    playing: "Playing sample events",
    complete: "Sample stream complete",
    interrupted: "Stream interrupted. Sample playback did not complete.",
  };
  return (
    <main className="ks">
      <h1>Chaos Monitor</h1>
      <ChaosRunPanel apiBasePath={apiBasePath} />
      <h2>Scripted playback</h2>
      <p>Plays four scripted events. This does not call MCP, execute a durable run,
        verify GitHub identity, or measure recovery.</p>
      <button type="button" onClick={start} disabled={status === "playing"}>
        Play sample telemetry
      </button>
      <p role="status">{labels[status]} · {events.length} sample events received</p>
      <div style={{ overflowX: "auto" }}>
        <table>
          <thead><tr><th>Sample</th><th>Scenario</th><th>Strategy</th><th>Simulated HTTP</th>
            <th>Finish reason</th></tr></thead>
          <tbody>{events.map((event) => (
            <tr key={event.call_counter}>
              <td>{event.call_counter}</td><td>{event.fault_category}</td>
              <td>{event.strategy}</td><td>{event.http_status}</td><td>{event.finish_reason}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </main>
  );
}
