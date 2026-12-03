import { useEffect } from "react";
import type { AlertTriage, TriageAction, TriageVerdict } from "./types";

const verdictText: Record<TriageVerdict, string> = {
  likely_real: "Likely real",
  uncertain: "Uncertain",
  likely_false: "Likely false alarm",
};

const actionText: Record<TriageAction, string> = {
  call_emergency_services: "Call emergency services",
  check_now: "Check on it now",
  monitor: "Keep an eye on it",
  dismiss: "Safe to dismiss",
};

const toolText: Record<string, string> = {
  get_recent_house_alerts: "recent alerts in this house",
  get_sound_history: "this sound's false-alarm history",
  get_device_health: "device health",
  get_classifier_output: "classifier runner-up labels",
};

/** Re-fetch the alert while the agent is still working. */
export function useTriagePolling(triage: AlertTriage | null | undefined, refresh: () => void) {
  const running = triage?.status === "running";
  useEffect(() => {
    if (!running) return;
    const timer = window.setTimeout(refresh, 3000);
    return () => window.clearTimeout(timer);
  }, [running, refresh, triage]);
}

/** Admin view: the agent's verdict, its evidence, and what it looked at. */
export function AdminTriageCard({ triage, onRerun }: { triage: AlertTriage | null | undefined; onRerun?: () => void }) {
  if (triage === undefined) return null;
  return (
    <section className="triage-card" aria-label="AI triage">
      <div className="triage-head">
        <h3>AI triage</h3>
        {onRerun && triage?.status !== "running" && <button className="secondary small" onClick={onRerun}>{triage ? "Re-run" : "Run triage"}</button>}
      </div>
      {triage === null && <p className="muted">No triage for this alert yet.</p>}
      {triage?.status === "running" && <p className="muted">The AI agent is reviewing the evidence…</p>}
      {triage?.status === "failed" && <p className="muted">Triage unavailable: {triage.error ?? "unknown error"}</p>}
      {triage?.status === "complete" && triage.verdict && <>
        <div className="triage-badges">
          <span className={`triage-verdict ${triage.verdict}`}>{verdictText[triage.verdict]}</span>
          {triage.urgency && <span className="status">{triage.urgency}</span>}
          {triage.recommended_action && <strong>{actionText[triage.recommended_action]}</strong>}
        </div>
        {triage.summary && <p>{triage.summary}</p>}
        {triage.reasons && triage.reasons.length > 0 && <ul className="triage-reasons">{triage.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>}
        {triage.owner_message && <p className="triage-owner"><small>Message for the owner</small>{triage.owner_message}</p>}
        <small className="muted">
          Checked {(triage.tool_calls ?? []).filter((name) => name in toolText).map((name) => toolText[name]).join(", ") || "the alert only"}
          {triage.model ? ` · ${triage.model}` : ""}
          {triage.elapsed_ms ? ` · ${(triage.elapsed_ms / 1000).toFixed(1)}s` : ""}
        </small>
      </>}
    </section>
  );
}

/** Owner view: plain advice only. No verdict internals, model names or scores. */
export function OwnerTriageCard({ triage }: { triage: AlertTriage | null | undefined }) {
  if (!triage || triage.status !== "complete" || !triage.owner_message) return null;
  return (
    <section className="triage-card" aria-label="Suggested next step">
      <h3>What we suggest</h3>
      <p>{triage.owner_message}</p>
      {triage.recommended_action && <strong>{actionText[triage.recommended_action]}</strong>}
    </section>
  );
}
