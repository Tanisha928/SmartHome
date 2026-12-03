import { useCallback, useEffect, useState } from "react";
import { friendlyLabel } from "../../lib/labels";
import { alertsApi } from "./api";
import { OwnerTriageCard, useTriagePolling } from "./TriageCard";
import type { Alert, AlertDetail } from "./types";

type Props = { alert: Alert; roomLabel: string; onClose: () => void; onChanged: () => void };

const when = (value: string | null | undefined) => value ? new Date(value).toLocaleString() : "—";
const stateText: Record<string, string> = { new: "Waiting for review", notified: "Contacts notified", acknowledged: "Being looked at", escalated: "Help requested", resolved: "Resolved", false_positive: "Marked as safe" };

/** H4: owner view of one alert. Never shows confidence, model, thresholds or raw IDs. */
export function OwnerAlertDetail({ alert, roomLabel, onClose, onChanged }: Props) {
  const [detail, setDetail] = useState<AlertDetail | null>(null);
  const [message, setMessage] = useState("");
  const load = useCallback(() => { alertsApi.detail(alert.alert_id).then(setDetail).catch(() => setMessage("Unable to load this alert.")); }, [alert.alert_id]);
  useEffect(load, [load]);
  useTriagePolling(detail?.triage, load);
  const current = detail ?? alert;
  const canDismiss = current.state === "new" || current.state === "notified";
  const resolved = detail?.history.slice().reverse().find((item) => item.to_state === "resolved" || item.to_state === "false_positive");

  async function dismiss() {
    try { await alertsApi.transition(alert.alert_id, "false_positive", current.state); setMessage("Marked as safe."); onChanged(); }
    catch { setMessage("This alert changed. Please refresh."); }
  }

  return (
    <aside className="detail-panel" aria-label="Alert details">
      <div className="panel-heading"><div><span className={`severity ${current.severity}`}>{current.severity}</span><h2>{friendlyLabel(current.sound_type)}</h2></div><button className="icon-button" onClick={onClose} aria-label="Close details">×</button></div>
      <div className="detail-grid"><span>Where</span><strong>{roomLabel}</strong><span>When</span><strong>{when(current.created_at)}</strong><span>Status</span><strong>{stateText[current.state] ?? current.state}</strong>{resolved && <><span>Closed</span><strong>{when(resolved.changed_at)}{resolved.actor_user_id === null ? " · automatically" : ""}</strong></>}</div>
      {detail && <>
        <OwnerTriageCard triage={detail.triage} />
        <section><h3>Recording</h3>{detail.clip_url ? <audio className="clip-player" controls preload="metadata" src={detail.clip_url} aria-label="Alert recording">Your browser cannot play this recording.</audio> : <p className="muted">Recording unavailable.</p>}</section>
        <section><h3>Who was notified</h3><div className="delivery-list">{detail.deliveries.length === 0 ? <p className="muted">No one has been notified yet.</p> : detail.deliveries.map((delivery) => <div className="delivery-row" key={delivery.notification_id}><div><strong>{delivery.recipient_label ?? "Contact"}</strong><small>{delivery.channel === "sms" ? "Text message" : "Email"}</small></div><span className={`status ${delivery.status}`}>{delivery.status === "sent" ? "Delivered" : delivery.status === "failed" ? "Not delivered" : "Sending"}</span></div>)}</div></section>
      </>}
      {canDismiss && <button className="secondary" onClick={() => void dismiss()}>Dismiss — this is fine</button>}
      {message && <p className="notice">{message}</p>}
    </aside>
  );
}
