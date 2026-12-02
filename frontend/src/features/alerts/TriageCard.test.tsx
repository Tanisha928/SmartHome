// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { AdminTriageCard, OwnerTriageCard } from "./TriageCard";
import type { AlertTriage } from "./types";

const complete: AlertTriage = {
  status: "complete",
  verdict: "likely_false",
  urgency: "routine",
  recommended_action: "monitor",
  summary: "Dog bark; most past dog-bark alerts here were dismissed.",
  reasons: ["3 of 4 past dog-bark alerts were false positives"],
  owner_message: "We heard a dog barking in the living room.",
  tool_calls: ["get_sound_history", "get_device_health", "submit_triage"],
  model: "anthropic.claude-opus-5-5",
  elapsed_ms: 4200,
};

afterEach(cleanup);

describe("AdminTriageCard", () => {
  it("shows verdict, evidence and what the agent checked", () => {
    render(<AdminTriageCard triage={complete} onRerun={() => undefined} />);
    expect(screen.getByText("Likely false alarm")).toBeTruthy();
    expect(screen.getByText("Keep an eye on it")).toBeTruthy();
    expect(screen.getByText(complete.reasons![0])).toBeTruthy();
    expect(screen.getByText(/this sound's false-alarm history, device health/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Re-run" })).toBeTruthy();
  });

  it("shows progress while running and hides the re-run button", () => {
    render(<AdminTriageCard triage={{ status: "running" }} onRerun={() => undefined} />);
    expect(screen.getByText(/reviewing the evidence/)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("renders nothing when triage is disabled on the server", () => {
    const { container } = render(<AdminTriageCard triage={undefined} />);
    expect(container.innerHTML).toBe("");
  });
});

describe("OwnerTriageCard", () => {
  it("shows only the plain-language advice", () => {
    render(<OwnerTriageCard triage={complete} />);
    expect(screen.getByText(complete.owner_message!)).toBeTruthy();
    expect(screen.queryByText(/opus/)).toBeNull();
    expect(screen.queryByText("Likely false alarm")).toBeNull();
    expect(screen.queryByText(complete.summary!)).toBeNull();
  });

  it("renders nothing until triage completes", () => {
    const { container } = render(<OwnerTriageCard triage={{ status: "running" }} />);
    expect(container.innerHTML).toBe("");
  });
});
