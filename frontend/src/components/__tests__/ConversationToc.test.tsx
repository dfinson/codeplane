import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it } from "vitest";
import { useStore, type TranscriptEntry } from "../../store";
import { ConversationToc } from "../ConversationToc";

function entry(eventId: string, kind: string, content: string): TranscriptEntry {
  return { jobId: "job", eventId, kind, content, timestamp: "2026-01-01T00:00:00Z" } as TranscriptEntry;
}

beforeEach(() => {
  useStore.setState({
    transcript: {
      job: [
        entry("q1", "message.user", "Fix the flaky login test please"),
        entry("a1", "message.assistant", "Retried the auth fixture"),
        entry("q2", "message.user", "Now also bump the timeout"),
        entry("a2", "message.assistant", "Raised it to 30 seconds"),
      ],
    },
    conversationTitles: { job: { q1: "Stabilize flaky login test" } },
  });
});

it("lists only exchanges the sidecar titled, with no verbatim fallback", () => {
  render(<ConversationToc jobId="job" onSelect={() => {}} />);
  expect(screen.getByText("Stabilize flaky login test")).toBeTruthy();
  expect(screen.queryByText("Now also bump the timeout")).toBeNull();
  expect(screen.queryByText(/Fix the flaky login test/)).toBeNull();
});

it("does not attribute an untitled exchange's reply to the previous entry", () => {
  render(<ConversationToc jobId="job" onSelect={() => {}} />);
  fireEvent.change(screen.getByLabelText("Search conversation"), { target: { value: "30 seconds" } });
  expect(screen.queryByText("Stabilize flaky login test")).toBeNull();
});
