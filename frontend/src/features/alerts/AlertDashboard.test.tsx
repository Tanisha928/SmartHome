// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { devicesApi } from "../devices/api";
import { alertsApi } from "./api";
import { AlertDashboard } from "./AlertDashboard";

const stats = { total: 7, by_severity: { high: 7 }, by_category: { security: 7 }, by_state: { new: 7 } };

beforeEach(() => {
  vi.spyOn(alertsApi, "list").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 100 });
  vi.spyOn(alertsApi, "falseStats").mockResolvedValue({ items: [] });
  vi.spyOn(alertsApi, "thresholds").mockResolvedValue({ items: [] });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("AlertDashboard analytics scope", () => {
  it("shows admins every house by default and lets them pick one", async () => {
    const statsCall = vi.spyOn(alertsApi, "stats").mockResolvedValue(stats);
    vi.spyOn(devicesApi, "listHouses").mockResolvedValue({ items: [{ house_id: 4, address_line: "Cloud Way" }], total: 1, page: 1, page_size: 100 } as never);
    render(<AlertDashboard role="admin" houseId={1} />);
    await waitFor(() => expect(statsCall).toHaveBeenCalledWith(undefined));
    expect(await screen.findByText("Total alerts")).toBeTruthy();
    const picker = screen.getByLabelText("Analytics scope");
    await screen.findByRole("option", { name: "House 4 · Cloud Way" });
    fireEvent.change(picker, { target: { value: "4" } });
    await waitFor(() => expect(statsCall).toHaveBeenLastCalledWith(4));
  });

  it("keeps owners on their own house", async () => {
    const statsCall = vi.spyOn(alertsApi, "stats").mockResolvedValue(stats);
    const houses = vi.spyOn(devicesApi, "listHouses");
    render(<AlertDashboard role="owner" houseId={4} />);
    await waitFor(() => expect(statsCall).toHaveBeenCalledWith(4));
    expect(screen.queryByLabelText("Analytics scope")).toBeNull();
    expect(houses).not.toHaveBeenCalled();
  });
});
