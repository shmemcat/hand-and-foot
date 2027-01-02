import { render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { RoundScoreSheet } from "./RoundScoreSheet";
import { roundRecordExample } from "../test/fixtures/roundRecord";

it("labels the latest completed round accurately when viewed mid-round during Round 2+", () => {
  const example = roundRecordExample();
  const round1 = example.history[0];
  const snapshot = {
    ...example,
    round: 2,
    phase: "play" as const,
    history: [round1],
    sides: example.sides.map((side) => ({
      ...side,
      score:
        round1.scores.find((score) => score.team === side.id)?.total ?? 0,
    })),
  };

  render(
    <RoundScoreSheet
      snapshot={snapshot}
      review={false}
      onClose={vi.fn()}
      onContinue={vi.fn()}
      onLeave={vi.fn()}
    />,
  );

  const dialog = screen.getByRole("dialog", { name: "Score sheet" });
  expect(within(dialog).getByRole("heading", { name: "SCORES" })).toBeTruthy();
  expect(within(dialog).getByText(round1.reason)).toBeTruthy();
  expect(within(dialog).getAllByText("Round 1")).toHaveLength(
    snapshot.sides.length,
  );
  expect(within(dialog).queryByText("Round 2")).toBeNull();
});

it("labels the completed round accurately during end-of-round review", () => {
  const example = roundRecordExample();
  const history = example.history.slice(0, 2);
  const snapshot = {
    ...example,
    round: 2,
    phase: "round_over" as const,
    history,
  };

  render(
    <RoundScoreSheet
      snapshot={snapshot}
      review={true}
      onClose={vi.fn()}
      onContinue={vi.fn()}
      onLeave={vi.fn()}
    />,
  );

  const dialog = screen.getByRole("dialog", { name: "Score sheet" });
  expect(
    within(dialog).getByRole("heading", { name: "Round 2 Scores" }),
  ).toBeTruthy();
  expect(within(dialog).getAllByText("Round 2")).toHaveLength(
    snapshot.sides.length,
  );
  const wentOutCards = dialog.querySelectorAll(
    '.side-result[data-went-out="true"]',
  );
  expect(wentOutCards).toHaveLength(1);
  expect(
    within(wentOutCards[0] as HTMLElement).getByRole("heading", {
      name: snapshot.sides[2].name,
    }),
  ).toBeTruthy();
});

it("omits the went-out highlight when no side went out or on final scores", () => {
  const example = roundRecordExample();
  const round2 = example.history[1];
  const noOutSnapshot = {
    ...example,
    round: 2,
    phase: "round_over" as const,
    history: [
      example.history[0],
      {
        ...round2,
        reason: "The stock ran out.",
        scores: round2.scores.map((score) => ({ ...score, goingOut: 0 })),
      },
    ],
  };

  const { rerender } = render(
    <RoundScoreSheet
      snapshot={noOutSnapshot}
      review={true}
      onClose={vi.fn()}
      onContinue={vi.fn()}
      onLeave={vi.fn()}
    />,
  );

  expect(
    screen
      .getByRole("dialog", { name: "Score sheet" })
      .querySelectorAll('.side-result[data-went-out="true"]'),
  ).toHaveLength(0);

  rerender(
    <RoundScoreSheet
      snapshot={{
        ...example,
        round: 3,
        phase: "finished",
        winners: [0],
      }}
      review={true}
      onClose={vi.fn()}
      onContinue={vi.fn()}
      onLeave={vi.fn()}
    />,
  );

  expect(
    screen
      .getByRole("dialog", { name: "Score sheet" })
      .querySelectorAll('.side-result[data-went-out="true"]'),
  ).toHaveLength(0);
});
