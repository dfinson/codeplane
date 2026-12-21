import { render } from "@testing-library/react";
import { createRef } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@xterm/xterm", () => ({
  Terminal: class {
    options: { fontSize?: number };
    constructor(options: { fontSize?: number } = {}) { this.options = { ...options }; }
    loadAddon() {}
    open() {}
    focus() {}
    dispose() {}
  },
}));
vi.mock("@xterm/addon-fit", () => ({ FitAddon: class { fit() {} } }));
vi.mock("@xterm/addon-search", () => ({ SearchAddon: class {} }));
vi.mock("@xterm/addon-web-links", () => ({ WebLinksAddon: class {} }));
vi.mock("@xterm/xterm/css/xterm.css", () => ({}));
vi.mock("../../hooks/useTerminalSocket", () => ({ useTerminalSocket: vi.fn() }));

import type { SearchAddon } from "@xterm/addon-search";
import { TerminalPanel } from "../TerminalPanel";

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
});

describe("TerminalPanel", () => {
  it("releases the parent's search addon when the terminal is disposed", () => {
    const ref = createRef<SearchAddon | null>() as React.MutableRefObject<SearchAddon | null>;
    const { unmount } = render(<TerminalPanel sessionId="s1" searchAddonRef={ref} />);
    expect(ref.current).not.toBeNull();
    unmount();
    expect(ref.current).toBeNull();
  });

  it("keeps the addon of the panel that replaced it", () => {
    const ref = createRef<SearchAddon | null>() as React.MutableRefObject<SearchAddon | null>;
    const { rerender } = render(<TerminalPanel key="a" sessionId="a" searchAddonRef={ref} />);
    const first = ref.current;
    rerender(<TerminalPanel key="b" sessionId="b" searchAddonRef={ref} />);
    expect(ref.current).not.toBeNull();
    expect(ref.current).not.toBe(first);
  });
});
