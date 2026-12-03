// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { alertsApi } from "./api";
import { DemoTriggerButton } from "./DemoTriggerButton";
import type { DemoTriggerResult } from "./types";

const sent: DemoTriggerResult = {
  event_id: 41,
  house_id: 4,
  room_id: 7,
  device_id: 9,
  sound_type: "glass_break",
  duplicate_window_seconds: 60,
  suppressed_as_duplicate: false,
  duplicate_of_alert_id: null,
  retry_after_seconds: 0,
};

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("DemoTriggerButton", () => {
  it("is hidden when the server has demo triggers off", async () => {
    const status = vi.spyOn(alertsApi, "demoStatus").mockResolvedValue({ enabled: false });
    const { container } = render(<DemoTriggerButton houseId={4} />);
    await waitFor(() => expect(status).toHaveBeenCalled());
    expect(container.innerHTML).toBe("");
  });

  it("sends a clip for the current house and says the alert is on its way", async () => {
    vi.spyOn(alertsApi, "demoStatus").mockResolvedValue({ enabled: true });
    const trigger = vi.spyOn(alertsApi, "triggerGlassBreak").mockResolvedValue(sent);
    render(<DemoTriggerButton houseId={4} />);
    fireEvent.click(await screen.findByRole("button", { name: "Trigger glass break" }));
    expect(trigger).toHaveBeenCalledWith(4);
    expect((await screen.findByRole("status")).textContent).toMatch(/event #41.*appear in a few seconds/);
  });

  it("tells the user when the trigger will be suppressed as a duplicate", async () => {
    vi.spyOn(alertsApi, "demoStatus").mockResolvedValue({ enabled: true });
    vi.spyOn(alertsApi, "triggerGlassBreak").mockResolvedValue({ ...sent, suppressed_as_duplicate: true, duplicate_of_alert_id: 12, retry_after_seconds: 35 });
    render(<DemoTriggerButton houseId={4} />);
    fireEvent.click(await screen.findByRole("button", { name: "Trigger glass break" }));
    const status = (await screen.findByRole("status")).textContent ?? "";
    expect(status).toMatch(/duplicate/);
    expect(status).toMatch(/alert #12/);
    expect(status).toMatch(/35 s/);
  });

  it("shows the server error", async () => {
    vi.spyOn(alertsApi, "demoStatus").mockResolvedValue({ enabled: true });
    vi.spyOn(alertsApi, "triggerGlassBreak").mockRejectedValue({ status: 404, message: "No enabled audio device in this house" });
    render(<DemoTriggerButton houseId={1} />);
    fireEvent.click(await screen.findByRole("button", { name: "Trigger glass break" }));
    expect((await screen.findByRole("status")).textContent).toBe("No enabled audio device in this house");
  });
});
