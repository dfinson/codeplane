import { afterEach, describe, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { ConnectionStatusIndicator } from "../ConnectionStatusIndicator";
import { useStore } from "../../store";

describe("ConnectionStatusIndicator", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("reports Offline when the browser loses network even if the stream still looks connected", () => {
    useStore.setState({ connectionStatus: "connected" } as never);
    const onLine = vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    render(<ConnectionStatusIndicator />);
    expect(screen.getByLabelText("Connection status: Connected")).toBeInTheDocument();

    onLine.mockReturnValue(false);
    act(() => { window.dispatchEvent(new Event("offline")); });
    expect(screen.getByLabelText("Connection status: Offline")).toBeInTheDocument();

    onLine.mockReturnValue(true);
    act(() => { window.dispatchEvent(new Event("online")); });
    expect(screen.getByLabelText("Connection status: Connected")).toBeInTheDocument();
  });
});
