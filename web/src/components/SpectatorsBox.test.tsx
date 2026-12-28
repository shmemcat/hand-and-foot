import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { GameMenu } from "./GameMenu";
import { SpectatorsBox } from "./SpectatorsBox";
import { profileIcons } from "../lib/profileIconData";
import type { Snapshot } from "../types";

it("stays hidden when there are no spectators", () => {
  const { container, rerender } = render(
    <SpectatorsBox spectators={{ users: [], guestCount: 0 }} />,
  );
  expect(container.firstChild).toBeNull();
  rerender(<SpectatorsBox />);
  expect(container.firstChild).toBeNull();
});

it("shows the numeric count on the trigger for a single signed-in spectator and profile icon with you badge in the popover", async () => {
  render(
    <SpectatorsBox
      spectators={{
        users: [{ name: "Emily", icon: "cat", you: true }],
        guestCount: 0,
      }}
    />,
  );
  const trigger = screen.getByRole("button", { name: "1 spectator watching" });
  expect(trigger.textContent).toBe("1");
  expect(trigger.querySelector("svg")).toBeTruthy();

  fireEvent.click(trigger);
  const dialog = await screen.findByRole("dialog", { name: "Watching (1)" });
  const content = within(dialog);
  expect(content.getByText("Emily")).toBeTruthy();
  expect(content.getByText("you")).toBeTruthy();
  expect(dialog.textContent).not.toMatch(/signed out/i);

  await waitFor(() => {
    const iconSvg = dialog.querySelector(".spectator-icon svg");
    expect(iconSvg?.getAttribute("viewBox")).toBe(profileIcons.cat.viewBox);
  });

  fireEvent.click(
    content.getByRole("button", { name: "Close spectators list" }),
  );
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(trigger);

  fireEvent.click(trigger);
  await screen.findByRole("dialog", { name: "Watching (1)" });
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(trigger);

  fireEvent.click(trigger);
  await screen.findByRole("dialog", { name: "Watching (1)" });
  fireEvent.pointerDown(document.body);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("shows numeric count for guests and mixed spectators without 'signed out' text", async () => {
  const { rerender } = render(
    <SpectatorsBox spectators={{ users: [], guestCount: 1 }} />,
  );
  const trigger = screen.getByRole("button", { name: "1 spectator watching" });
  expect(trigger.textContent).toBe("1");
  fireEvent.click(trigger);
  const oneGuestDialog = await screen.findByRole("dialog", {
    name: "Watching (1)",
  });
  expect(within(oneGuestDialog).getByText("1 guest")).toBeTruthy();
  expect(oneGuestDialog.textContent).not.toMatch(/signed out/i);

  rerender(
    <SpectatorsBox
      spectators={{
        users: [
          { name: "Alice", icon: "cat", you: true },
          { name: "Ben", icon: "crown", you: false },
        ],
        guestCount: 2,
      }}
    />,
  );
  const multiTrigger = screen.getByRole("button", {
    name: "4 spectators watching",
  });
  expect(multiTrigger.textContent).toBe("4");
  const dialog = await screen.findByRole("dialog", { name: "Watching (4)" });
  const list = within(dialog);
  expect(list.getByText("Alice")).toBeTruthy();
  expect(list.getByText("Ben")).toBeTruthy();
  expect(list.getAllByText("you")).toHaveLength(1);
  expect(list.getByText("2 guests")).toBeTruthy();
  expect(dialog.textContent).not.toMatch(/signed out/i);
});

it("mounts cleanly when transitioning from 0 spectators and enforces mutual exclusion with sibling game menus", async () => {
  const snapshot = {
    sides: [],
    players: [],
    phase: "play",
    playMode: "online",
    round: 1,
    targetScore: 10000,
  } as unknown as Snapshot;

  const { rerender } = render(
    <GameMenu
      snapshot={snapshot}
      showSpectators
      spectators={{ users: [], guestCount: 0 }}
      onView={vi.fn()}
      onScores={vi.fn()}
      onLeave={vi.fn()}
    />,
  );
  expect(screen.queryByRole("button", { name: /spectator/i })).toBeNull();

  rerender(
    <GameMenu
      snapshot={snapshot}
      showSpectators
      spectators={{
        users: [{ name: "Sam", icon: "cat", you: false }],
        guestCount: 0,
      }}
      onView={vi.fn()}
      onScores={vi.fn()}
      onLeave={vi.fn()}
    />,
  );

  const spectatorsTrigger = screen.getByRole("button", {
    name: "1 spectator watching",
  });
  const reference = screen.getByTitle("Scoring cheat sheet");
  const menu = screen.getByLabelText("Game information and scores");

  expect(
    spectatorsTrigger.compareDocumentPosition(reference) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    reference.compareDocumentPosition(menu) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();

  fireEvent.click(spectatorsTrigger);
  await waitFor(() =>
    expect(spectatorsTrigger.closest("details")?.open).toBe(true),
  );
  fireEvent.click(reference);
  await waitFor(() => expect(reference.closest("details")?.open).toBe(true));
  expect(spectatorsTrigger.closest("details")?.open).toBe(false);
  fireEvent.click(spectatorsTrigger);
  await waitFor(() =>
    expect(spectatorsTrigger.closest("details")?.open).toBe(true),
  );
  expect(reference.closest("details")?.open).toBe(false);
  fireEvent.click(menu);
  await waitFor(() => expect(menu.closest("details")?.open).toBe(true));
  expect(spectatorsTrigger.closest("details")?.open).toBe(false);
});
