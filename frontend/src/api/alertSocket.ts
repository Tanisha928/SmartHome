import { apiRequest, socketUrl } from "./apiClient";
import type { Alert, AlertPage } from "../features/alerts/types";

export type SocketState = "disconnected" | "connecting" | "catching_up" | "live" | "backoff_polling" | "refreshing_token";
type Options = { houseIds: number[]; token: string; refreshToken?: () => Promise<string | null>; onState: (state: SocketState) => void; onAlerts: (alerts: Alert[]) => void; onMessage: (event: { type: "alert.created" | "alert.updated"; alert: Alert }) => void };

export class AlertSocket {
  private socket: WebSocket | null = null;
  private timer: number | undefined;
  private pollTimer: number | undefined;
  private attempt = 0;
  private lastSeen: string | undefined;
  private token: string;
  constructor(private readonly options: Options) { this.token = options.token; }
  start() { this.connect(); this.pollTimer = window.setInterval(() => this.poll(), 30_000); }
  stop() { if (this.timer) window.clearTimeout(this.timer); if (this.pollTimer) window.clearInterval(this.pollTimer); this.socket?.close(); this.socket = null; this.options.onState("disconnected"); }
  private connect() {
    this.options.onState("connecting");
    // Retire any previous socket first so a retry never leaves two sockets open.
    const previous = this.socket;
    this.socket = null;
    if (previous) { previous.onclose = null; previous.onerror = null; previous.onmessage = null; previous.close(); }
    // One house → scope the socket to it; otherwise admins join the all-houses group.
    const houseId = this.options.houseIds.length === 1 ? this.options.houseIds[0] : undefined;
    this.socket = new WebSocket(socketUrl("/ws/alerts", { house_id: houseId }), ["bearer", this.token]);
    this.socket.onopen = () => { this.options.onState("catching_up"); void this.catchUp(); };
    this.socket.onmessage = (message) => { const event = JSON.parse(String(message.data)) as { type: "alert.created" | "alert.updated"; alert: Alert }; if (event.type !== "alert.created" && event.type !== "alert.updated") return; if (event.alert) this.lastSeen = event.alert.updated_at ?? event.alert.created_at ?? this.lastSeen; this.options.onMessage(event); this.options.onState("live"); };
    this.socket.onclose = () => { if (this.socket) void this.reconnectAfterClose(); };
    this.socket.onerror = () => this.socket?.close();
  }
  /** REST catch-up URL: scoped to the socket's house, and `updated_since` only once something was seen (an empty value is a 400). */
  private catchUpPath() {
    const params = new URLSearchParams();
    if (this.options.houseIds.length === 1) params.set("house_id", String(this.options.houseIds[0]));
    if (this.lastSeen) params.set("updated_since", this.lastSeen);
    const query = params.toString();
    return query ? `/api/alerts?${query}` : "/api/alerts";
  }
  private async catchUp() { try { const page = await apiRequest<AlertPage>(this.catchUpPath()); this.options.onAlerts(page.items); this.options.onState("live"); this.attempt = 0; } catch { this.options.onState("backoff_polling"); this.poll(); this.scheduleRetry(); } }
  private poll() { this.options.onState("backoff_polling"); void apiRequest<AlertPage>(this.catchUpPath()).then((page) => { this.options.onAlerts(page.items); this.options.onState("live"); }).catch(() => undefined); }
  private async reconnectAfterClose() { if (this.options.refreshToken) { this.options.onState("refreshing_token"); const token = await this.options.refreshToken(); if (token) { this.token = token; this.attempt = 0; this.connect(); return; } } this.scheduleRetry(); }
  private scheduleRetry() { this.attempt += 1; const delay = Math.min(30_000, 1_000 * 2 ** (this.attempt - 1)); this.options.onState("backoff_polling"); this.timer = window.setTimeout(() => this.connect(), delay); }
}
