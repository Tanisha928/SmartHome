import { useEffect, useState } from "react";
import { alertsApi } from "./api";
import type { DemoTriggerResult } from "./types";

type Props = { houseId: number };

export function demoTriggerMessage(result: DemoTriggerResult): string {
  if (result.suppressed_as_duplicate) {
    return `Clip sent (event #${result.event_id}), but a glass break in this room already alerted within the last ${result.duplicate_window_seconds} s, so it will be folded into alert #${result.duplicate_of_alert_id} as a duplicate. Try again in ${result.retry_after_seconds} s for a new alert.`;
  }
  return `Glass-break clip sent from device #${result.device_id} (event #${result.event_id}). The cloud model scores it now; the alert should appear in a few seconds.`;
}

/** Admin-only live-demo button: sends a real glass-break clip through ingest, SQS and the model. */
export function DemoTriggerButton({ houseId }: Props) {
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ text: string; tone: "info" | "warn" | "error" } | null>(null);

  useEffect(() => {
    let live = true;
    alertsApi.demoStatus().then((status) => { if (live) setEnabled(status.enabled); }).catch(() => undefined);
    return () => { live = false; };
  }, []);

  if (!enabled) return null;

  async function trigger() {
    setBusy(true);
    setNotice(null);
    try {
      const result = await alertsApi.triggerGlassBreak(houseId);
      setNotice({ text: demoTriggerMessage(result), tone: result.suppressed_as_duplicate ? "warn" : "info" });
    } catch (error) {
      const message = (error as { message?: string })?.message ?? "Unable to trigger the demo clip.";
      setNotice({ text: message, tone: "error" });
    } finally {
      setBusy(false);
    }
  }

  return <span className="demo-trigger">
    <button className="secondary" onClick={() => void trigger()} disabled={busy}>{busy ? "Sending clip…" : "Trigger glass break"}</button>
    {notice && <span role="status" className={notice.tone === "error" ? "error-banner demo-trigger-notice" : "notice demo-trigger-notice"}>{notice.text}</span>}
  </span>;
}
