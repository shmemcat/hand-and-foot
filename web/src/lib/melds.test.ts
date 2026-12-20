import { expect, it } from "vitest";
import type { Card, Meld } from "../types";
import {
  canExtendMeld,
  detectMeldKind,
  isValidMeld,
  pickupPlayableCards,
} from "./melds";

function cards(...ranks: string[]): Card[] {
  return ranks.map((rank, index) => ({
    id: `${index}:hearts:${rank}`,
    rank,
    suit: "hearts",
    value: 5,
    wild: rank === "2" || rank === "Joker",
    redThree: rank === "3",
  }));
}

it.each([
  ["natural matching pile", ["8", "8", "8"], "set"],
  ["seven-card matching book", Array(7).fill("8"), "set"],
  ["matching book longer than seven", Array(12).fill("8"), "set"],
  ["initial dirty meld with two naturals", ["8", "8", "2"], "set"],
  ["initial dirty meld with a Joker", ["8", "8", "Joker"], "set"],
  ["dirty pile with three naturals", ["8", "8", "8", "2", "Joker"], "set"],
  ["dirty pile with four naturals", ["8", "8", "8", "8", "2"], "set"],
  ["dirty pile with a Joker", ["8", "8", "8", "8", "Joker"], "set"],
  [
    "dirty book with a natural majority",
    ["8", "8", "8", "8", "2", "2", "Joker"],
    "set",
  ],
  ["natural pile of twos", ["2", "2", "2"], "set"],
  ["clean book of twos", Array(7).fill("2"), "set"],
  ["twos with a Joker", ["2", "2", "Joker"], "set"],
  [
    "dirty book of twos",
    ["2", "2", "2", "2", "Joker", "Joker", "Joker"],
    "set",
  ],
  ["straight flush in selection order", ["5", "6", "7"], "run"],
  ["straight flush in any selection order", ["7", "5", "6"], "run"],
  ["ace-high straight flush", ["Q", "K", "A"], "run"],
  [
    "straight flush longer than seven",
    ["4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"],
    "run",
  ],
] as const)("detects a %s", (_, ranks, kind) => {
  expect(detectMeldKind(cards(...ranks))).toBe(kind);
});

it.each([
  ["no cards", []],
  ["a pair", ["8", "8"]],
  ["mixed ranks", ["8", "8", "Q"]],
  ["Joker-only pile", ["Joker", "Joker", "Joker"]],
  ["more wilds than naturals", ["8", "2", "Joker"]],
  ["equal naturals and wilds in an initial meld", ["8", "8", "2", "Joker"]],
  [
    "equal naturals and wilds in a larger pile",
    ["8", "8", "8", "2", "2", "Joker"],
  ],
  ["equal twos and Jokers", ["2", "2", "Joker", "Joker"]],
  ["more Jokers than twos", ["2", "Joker", "Joker"]],
  ["twos remain wild with an ordinary rank", ["8", "2", "2"]],
  ["threes", ["3", "3", "3"]],
  ["gaps in a straight flush", ["5", "7", "8"]],
  ["duplicate run ranks from separate decks", ["5", "6", "6", "7"]],
  ["wild in a straight flush", ["5", "2", "7"]],
  ["threes in a straight flush", ["3", "4", "5"]],
  ["ace wrapping to four", ["Q", "K", "A", "4"]],
] as const)("rejects %s", (_, ranks) => {
  expect(detectMeldKind(cards(...ranks))).toBeNull();
});

it("rejects mixed suits in a run and duplicate physical cards", () => {
  const mixed = cards("5", "6", "7");
  mixed[1].suit = "clubs";
  expect(detectMeldKind(mixed)).toBeNull();
  const repeated = cards("8")[0];
  expect(detectMeldKind([repeated, repeated, repeated])).toBeNull();
});

it("preserves the type when adding cards to an existing pile", () => {
  expect(isValidMeld(cards("5", "6", "7", "8"), "set")).toBe(false);
  expect(isValidMeld(cards("8", "8", "8", "8"), "run")).toBe(false);
});

function pickupPile(ranks: string[]): Meld {
  return {
    id: "target",
    creator: "you",
    kind: "set",
    rank: ranks[0],
    cards: cards(...ranks),
    complete: ranks.length >= 7,
    dirty: ranks.includes("Joker"),
    bonus: 0,
  };
}
const discard: Card = {
  id: "discard",
  rank: "8",
  suit: "hearts",
  value: 5,
  wild: false,
  redThree: false,
};

it("allows matching naturals and usable wilds while excluding unrelated cards and threes", () => {
  const hand = cards("8", "8", "Joker", "2", "K", "3");
  expect([...pickupPlayableCards(hand, discard, [])]).toEqual(
    hand.slice(0, 4).map((card) => card.id),
  );
});

it.each(["4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"])(
  "allows a discarded %s with one matching hand card and either wild, in either selection order",
  (rank) => {
    for (const wild of ["Joker", "2"]) {
      const hand = cards(rank, wild);
      const top = { ...discard, rank };
      for (const selected of [[], [hand[0].id], [hand[1].id]])
        expect([...pickupPlayableCards(hand, top, [], selected)]).toEqual(
          hand.map((card) => card.id),
        );
    }
  },
);

it("requires a complete valid meld and preserves the natural majority during pickup", () => {
  for (const hand of [cards("8"), cards("Joker", "2"), cards("K", "Joker")])
    expect([...pickupPlayableCards(hand, discard, [])]).toEqual([]);
  const hand = cards("8", "Joker", "2");
  expect([...pickupPlayableCards(hand, discard, [])]).toEqual(
    hand.map((card) => card.id),
  );
  expect([
    ...pickupPlayableCards(hand, discard, [], [hand[1].id, hand[2].id]),
  ]).toEqual([]);
});

it("finds straight-flush completions, excludes gaps, wrong suits and duplicate ranks, and follows the selection", () => {
  const hand = cards("6", "7", "9", "10", "Q", "8", "7");
  hand[6].suit = "clubs";
  const options = pickupPlayableCards(hand, discard, [], [hand[1].id]);
  expect([...options]).toEqual(hand.slice(0, 4).map((card) => card.id));
  expect([...pickupPlayableCards(cards("6", "9", "J"), discard, [])]).toEqual(
    [],
  );
});

it("allows existing or new pickup piles while excluding six-card targets", () => {
  const hand = cards("8", "Joker", "Q").map((card) => ({
    ...card,
    id: `hand-${card.id}`,
  }));
  expect([
    ...pickupPlayableCards(hand, discard, [pickupPile(["8", "8", "8"])]),
  ]).toEqual(hand.slice(0, 2).map((card) => card.id));
  expect([
    ...pickupPlayableCards(hand.slice(1), discard, [
      pickupPile(Array(6).fill("8")),
    ]),
  ]).toEqual([]);
  expect([
    ...pickupPlayableCards(hand, discard, [pickupPile(Array(6).fill("8"))]),
  ]).toEqual(hand.slice(0, 2).map((card) => card.id));
});

it("keeps a natural majority when suggesting additional wild cards", () => {
  const hand = cards("Joker", "Joker").map((card) => ({
    ...card,
    id: `hand-${card.id}`,
  }));
  const target = pickupPile(["8", "8", "Joker"]);
  expect([...pickupPlayableCards(hand, discard, [target])]).toEqual(
    hand.map((card) => card.id),
  );
  expect([
    ...pickupPlayableCards(hand, discard, [target], [hand[0].id]),
  ]).toEqual([hand[0].id]);
});

it.each(["8", "2"])(
  "preserves a completed clean book of %s while allowing natural additions",
  (rank) => {
    const target = pickupPile(Array(7).fill(rank));
    const [natural, joker] = cards(rank, "Joker").map((card) => ({
      ...card,
      id: `hand-${card.id}`,
    }));
    expect(canExtendMeld(target, [natural])).toBe(true);
    expect(canExtendMeld(target, [joker])).toBe(false);
    expect(canExtendMeld(target, [natural, joker])).toBe(false);
  },
);

it("allows a wild to close an open clean pile, and only extends a dirty book with a natural majority", () => {
  const [wild] = cards("Joker").map((card) => ({
    ...card,
    id: `hand-${card.id}`,
  }));
  expect(canExtendMeld(pickupPile(Array(6).fill("8")), [wild])).toBe(true);
  expect(
    canExtendMeld(pickupPile(["8", "8", "8", "8", "8", "Joker", "Joker"]), [
      wild,
    ]),
  ).toBe(true);
  expect(
    canExtendMeld(pickupPile(["8", "8", "8", "8", "Joker", "Joker", "Joker"]), [
      wild,
    ]),
  ).toBe(false);
});

it("preserves a completed clean book while allowing pickup into a separate dirty pile", () => {
  const hand = cards("8", "Joker").map((card) => ({
    ...card,
    id: `hand-${card.id}`,
  }));
  const clean = pickupPile(Array(7).fill("8"));
  expect([...pickupPlayableCards(hand, discard, [clean])]).toEqual(
    hand.map((card) => card.id),
  );
  expect([
    ...pickupPlayableCards(hand, discard, [clean], [hand[1].id]),
  ]).toEqual(hand.map((card) => card.id));
  expect(canExtendMeld(clean, [discard, ...hand])).toBe(false);
});

it("rejects pickup guidance for a three", () => {
  expect(
    pickupPlayableCards(cards("8", "8"), { ...discard, rank: "3" }, []).size,
  ).toBe(0);
});

it.each(["2", "Joker"])(
  "offers matching pairs for a discarded %s and follows the selected rank",
  (rank) => {
    const top = { ...discard, rank, wild: true };
    const hand = cards("K", "K", "Q", "Q", "A", "Joker", "3");
    expect([...pickupPlayableCards(hand, top, [])]).toEqual(
      hand.slice(0, 4).map((card) => card.id),
    );
    expect([...pickupPlayableCards(hand, top, [], [hand[0].id])]).toEqual(
      hand.slice(0, 2).map((card) => card.id),
    );
    expect(pickupPlayableCards(cards("K", "Joker"), top, []).size).toBe(0);
  },
);

it.each(["2", "Joker"])("allows a discarded %s in a meld of twos", (rank) => {
  const hand = cards("2", "2");
  expect([
    ...pickupPlayableCards(hand, { ...discard, rank, wild: true }, []),
  ]).toEqual(hand.map((card) => card.id));
});

it("preserves book restrictions when suggesting hand cards for a discarded wild", () => {
  const top = { ...discard, rank: "Joker", wild: true };
  const hand = cards("8").map((card) => ({ ...card, id: `hand-${card.id}` }));
  expect([
    ...pickupPlayableCards(hand, top, [pickupPile(["8", "8", "8"])]),
  ]).toEqual([hand[0].id]);
  for (const count of [6, 7]) {
    expect(
      pickupPlayableCards(hand, top, [pickupPile(Array(count).fill("8"))]).size,
    ).toBe(0);
  }
  const joker = cards("Joker").map((card) => ({
    ...card,
    id: `hand-${card.id}`,
  }));
  expect(
    pickupPlayableCards(joker, top, [
      pickupPile(["8", "8", "8", "8", "Joker", "Joker", "Joker"]),
    ]).size,
  ).toBe(0);
});

it("rejects ordinary natural cards added to a pile or book of twos instead of mutating its rank", () => {
  const fives = cards("5", "5", "5", "5").map((card) => ({
    ...card,
    id: `hand-${card.id}`,
  }));
  const moreFives = cards("5", "5", "5", "5", "5", "5", "5", "5").map(
    (card) => ({ ...card, id: `hand-more-${card.id}` }),
  );
  const openTwos = pickupPile(["2", "2", "2"]);
  const dirtyTwos = pickupPile(["2", "2", "2", "2", "Joker", "Joker", "Joker"]);
  const cleanTwos = pickupPile(Array(7).fill("2"));

  expect(canExtendMeld(openTwos, fives)).toBe(false);
  expect(canExtendMeld(dirtyTwos, moreFives)).toBe(false);
  expect(canExtendMeld(cleanTwos, moreFives)).toBe(false);
  expect(
    canExtendMeld(
      openTwos,
      cards("3").map((card) => ({ ...card, id: `hand-${card.id}` })),
    ),
  ).toBe(false);

  const [two, joker] = cards("2", "Joker").map((card) => ({
    ...card,
    id: `hand-valid-${card.id}`,
  }));
  expect(canExtendMeld(openTwos, [two, joker])).toBe(true);
});

it("does not suggest picking up an ordinary discard into an existing pile of twos", () => {
  const fiveDiscard: Card = { ...discard, id: "discard-5", rank: "5" };
  const openTwos = pickupPile(["2", "2", "2"]);
  // Only one 5 in hand cannot form a new set of 5s, and must not hijack the 2s pile.
  const singleFive = cards("5").map((card) => ({
    ...card,
    id: `hand-${card.id}`,
  }));
  expect(pickupPlayableCards(singleFive, fiveDiscard, [openTwos]).size).toBe(0);
});
