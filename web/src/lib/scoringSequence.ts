import type { Card, Meld } from "../types";

export type ScoringScenario = {
  id: string;
  label: string;
  reason: string;
  hand: Card[];
  foot: Card[];
  melds: Meld[];
  reds: Card[];
  goingOut: number;
};
export type ScoreTransfer = {
  card: Card;
  source: "hand" | "table" | "foot" | "holding";
  target: "hand" | "table" | "reconciled" | "debt" | "count";
  paired?: boolean;
};
export type ScoreBeat = {
  kind:
    | "ready"
    | "wait"
    | "gather"
    | "pair"
    | "break"
    | "uncovered"
    | "return"
    | "settled"
    | "bonus"
    | "base"
    | "count"
    | "total";
  title: string;
  duration: number;
  hand: Card[];
  melds: Meld[];
  reds: Card[];
  gathered: boolean;
  penalizedReds: Card[];
  redsQualified: boolean;
  redsBroken: boolean;
  pointsLeft: Record<string, number>;
  remaining: number;
  reconciled: number;
  uncovered: number;
  reconciledCards: number;
  debtCards: number;
  base: number;
  cardValue: number;
  broken: string[];
  lines: { label: string; points: number; type: "base" | "cards" }[];
  transfers: ScoreTransfer[];
  activePile?: string;
  delta?: number;
};
export const rawCardValue = (card: Card) => (card.redThree ? 5 : card.value);
export const debtCardValue = (card: Card) => Math.abs(card.value);

/** Partially spent cards stay beside the settlement pile until resolution. */
export function scoringHeldCards(beat: ScoreBeat): Card[] {
  if (!["pair", "break", "uncovered", "wait"].includes(beat.kind)) return [];
  return [
    ...beat.hand.filter(
      (face) =>
        beat.pointsLeft[face.id] > 0 &&
        beat.pointsLeft[face.id] < debtCardValue(face),
    ),
    ...[...beat.melds.flatMap((meld) => meld.cards), ...beat.reds].filter(
      (face) =>
        beat.pointsLeft[face.id] > 0 &&
        beat.pointsLeft[face.id] < rawCardValue(face),
    ),
  ];
}

const cardMatchTier = (value: number, needed: number) =>
  value === needed ? 0 : value < needed ? 1 : 2;

const compareTableCards = (
  a: { face: Card; pile: string },
  b: { face: Card; pile: string },
  needed: number,
  tableValue: (face: Card) => number,
) => {
  const aValue = tableValue(a.face);
  const bValue = tableValue(b.face);
  const tierDiff =
    cardMatchTier(aValue, needed) - cardMatchTier(bValue, needed);
  if (tierDiff) return tierDiff;
  const gapDiff = Math.abs(aValue - needed) - Math.abs(bValue - needed);
  if (gapDiff) return gapDiff;
  const aPartial = Number(aValue < rawCardValue(a.face));
  const bPartial = Number(bValue < rawCardValue(b.face));
  if (aPartial !== bPartial) return bPartial - aPartial;
  return a.face.id.localeCompare(b.face.id);
};

/** A supplied settlement follows accepted server bonus-break order while matching card values cleanly. */
export function scoringSequence(
  scenario: ScoringScenario,
  settlement?: {
    pileIds: string[];
    complete: boolean;
    qualified?: boolean;
  },
): ScoreBeat[] {
  const redsQualified = settlement?.qualified ?? scenario.reds.length >= 3;
  const redDebt = redsQualified ? 0 : scenario.reds.length * 300;
  const debt = [...scenario.hand, ...scenario.foot].reduce(
    (sum, face) => sum + debtCardValue(face),
    redDebt,
  );
  let state: ScoreBeat = {
    kind: "ready",
    title: scenario.reason,
    duration: 1200,
    hand: [...scenario.hand],
    melds: scenario.melds.map((meld) => ({ ...meld, cards: [...meld.cards] })),
    reds: [...scenario.reds],
    gathered: !scenario.foot.length,
    penalizedReds: [],
    redsQualified,
    redsBroken: false,
    pointsLeft: {},
    remaining: debt,
    reconciled: 0,
    uncovered: 0,
    reconciledCards: 0,
    debtCards: 0,
    base: 0,
    cardValue: 0,
    broken: [],
    lines: [],
    transfers: [],
  };
  const beats: ScoreBeat[] = [state];
  const add = (change: Partial<ScoreBeat>) => {
    state = {
      ...state,
      transfers: [],
      activePile: undefined,
      delta: undefined,
      duration: 850,
      ...change,
    };
    beats.push(state);
  };
  const handValue = (face: Card) =>
    state.pointsLeft[face.id] ?? debtCardValue(face);
  const tableValue = (face: Card) =>
    state.pointsLeft[face.id] ?? rawCardValue(face);
  const removeTable = (ids: Set<string>, melds = state.melds) =>
    melds
      .map((meld) => ({
        ...meld,
        cards: meld.cards.filter((face) => !ids.has(face.id)),
      }))
      .filter((meld) => meld.cards.length);
  const paymentFit = (cards: Card[], target: number) => {
    const pool = cards.map((face) => ({
      id: face.id,
      value: tableValue(face),
    }));
    let left = target;
    let splitRemainder = 0;
    let used = 0;
    while (left > 0 && pool.length) {
      let best = 0;
      for (let index = 1; index < pool.length; index++) {
        const current = pool[index];
        const chosen = pool[best];
        const tierDiff =
          cardMatchTier(current.value, left) -
          cardMatchTier(chosen.value, left);
        if (
          tierDiff < 0 ||
          (tierDiff === 0 &&
            (Math.abs(current.value - left) < Math.abs(chosen.value - left) ||
              (Math.abs(current.value - left) ===
                Math.abs(chosen.value - left) &&
                current.id.localeCompare(chosen.id) < 0)))
        )
          best = index;
      }
      const [{ value }] = pool.splice(best, 1);
      const payment = Math.min(left, value);
      left -= payment;
      if (payment < value) splitRemainder = value - payment;
      used++;
    }
    return { split: Number(splitRemainder > 0), splitRemainder, used };
  };
  const automaticBonusPile = () => {
    const choices = state.melds
      .filter((meld) => meld.complete)
      .map((meld) => ({
        id: meld.id,
        cards: meld.cards,
        points: meld.cards.reduce((sum, face) => sum + tableValue(face), 0),
        bonus: meld.bonus,
      }));
    if (state.reds.length)
      choices.push({
        id: "reds",
        cards: state.reds,
        points: state.reds.length * 5,
        bonus: state.redsQualified ? scenario.reds.length * 300 : 0,
      });
    const choiceMap = new Map(choices.map((choice) => [choice.id, choice]));
    const target = Math.min(
      state.remaining,
      choices.reduce((sum, choice) => sum + choice.points, 0),
    );
    const planBetter = (
      candidate: { cost: number; ids: string[] },
      previous: { cost: number; ids: string[] },
      covered: number,
    ) => {
      if (candidate.cost !== previous.cost)
        return candidate.cost < previous.cost;
      if (candidate.ids.length !== previous.ids.length)
        return candidate.ids.length < previous.ids.length;
      if (covered < target) return false;
      const candidateFit = paymentFit(
        candidate.ids.flatMap((id) => choiceMap.get(id)?.cards ?? []),
        target,
      );
      const previousFit = paymentFit(
        previous.ids.flatMap((id) => choiceMap.get(id)?.cards ?? []),
        target,
      );
      return (
        candidateFit.split < previousFit.split ||
        (candidateFit.split === previousFit.split &&
          (candidateFit.splitRemainder < previousFit.splitRemainder ||
            (candidateFit.splitRemainder === previousFit.splitRemainder &&
              candidateFit.used < previousFit.used)))
      );
    };
    const plans = new Map<number, { cost: number; ids: string[] }>([
      [0, { cost: 0, ids: [] }],
    ]);
    for (const choice of choices)
      for (const [covered, plan] of [...plans]) {
        const next = Math.min(target, covered + choice.points);
        const candidate = {
          cost: plan.cost + choice.bonus,
          ids: [...plan.ids, choice.id],
        };
        const previous = plans.get(next);
        if (!previous || planBetter(candidate, previous, next))
          plans.set(next, candidate);
      }
    return plans.get(target)?.ids[0];
  };
  if (scenario.foot.length)
    add({
      kind: "gather",
      title: `Bring all ${scenario.foot.length} foot cards into your hand.`,
      duration: 1800,
      hand: [...scenario.hand, ...scenario.foot],
      gathered: true,
      transfers: scenario.foot.map((face) => ({
        card: face,
        source: "foot",
        target: "hand",
      })),
    });
  if (redDebt)
    add({
      kind: "gather",
      title: `${state.reds.length} committed red 3s add ${redDebt} points of debt. Cover them with your table cards.`,
      duration: 1800,
      hand: [...state.hand, ...state.reds],
      penalizedReds: [...state.reds],
      reds: [],
      transfers: state.reds.map((face) => ({
        card: face,
        source: "table",
        target: "hand",
      })),
    });
  for (const handCard of [...state.hand]) {
    while (state.hand.some((face) => face.id === handCard.id)) {
      const needed = handValue(handCard);
      const remainingIds = settlement
        ? settlement.pileIds.filter((id) =>
            id.startsWith("reds:")
              ? state.reds.length > 0
              : state.melds.some(
                  (meld) => meld.id === id && meld.cards.length > 0,
                ),
          )
        : [];
      const acceptedPile = remainingIds[0];
      const acceptedBook = state.melds.find((meld) => meld.id === acceptedPile);
      let available: { face: Card; pile: string }[] = [];
      if (settlement) {
        const isIntactBonus = (id: string) =>
          id.startsWith("reds:")
            ? state.redsQualified && !state.redsBroken
            : Boolean(state.melds.find((meld) => meld.id === id)?.complete);
        const nextBonusIndex = remainingIds.findIndex(isIntactBonus);
        const openIds =
          nextBonusIndex === -1
            ? remainingIds
            : remainingIds.slice(0, nextBonusIndex);
        for (const id of openIds) {
          if (id.startsWith("reds:")) {
            available.push(
              ...state.reds.map((face) => ({ face, pile: "reds" })),
            );
          } else {
            const meld = state.melds.find((item) => item.id === id);
            if (meld && !meld.complete)
              available.push(
                ...meld.cards.map((face) => ({ face, pile: meld.id })),
              );
          }
        }
        if (settlement.complete && nextBonusIndex === -1) {
          const included = new Set(openIds);
          for (const meld of state.melds) {
            if (!meld.complete && !included.has(meld.id))
              available.push(
                ...meld.cards.map((face) => ({ face, pile: meld.id })),
              );
          }
        }
      } else {
        available = state.melds
          .filter((meld) => !meld.complete)
          .flatMap((meld) =>
            meld.cards.map((face) => ({ face, pile: meld.id })),
          );
        if (state.redsBroken && state.reds.length)
          available.push(
            ...state.reds.map((face) => ({ face, pile: "reds" })),
          );
      }
      if (!available.length) {
        const automaticPile = settlement ? undefined : automaticBonusPile();
        const book = settlement
          ? acceptedBook?.complete
            ? acceptedBook
            : undefined
          : state.melds.find((meld) => meld.id === automaticPile);
        if (book) {
          add({
            kind: "break",
            title: `${book.rank}’s book opens for reconciliation.`,
            duration: 1400,
            activePile: book.id,
            broken: [...state.broken, book.id],
            melds: state.melds.map((meld) =>
              meld.id === book.id
                ? { ...meld, complete: false, bonusLost: true }
                : meld,
            ),
            transfers: book.cards.map((face) => ({
              card: face,
              source: "table",
              target: "table",
            })),
          });
          available = book.cards.map((face) => ({ face, pile: book.id }));
        }
      }
      if (
        !available.length &&
        (!settlement || acceptedPile?.startsWith("reds:"))
      )
        available = state.reds.map((face) => ({ face, pile: "reds" }));
      if (!available.length) {
        if (settlement && !settlement.complete) {
          add({
            kind: "wait",
            title: "Settling your remaining cards automatically.",
            duration: 0,
          });
          return beats;
        }
        if (
          state.pointsLeft[handCard.id] > 0 &&
          needed < debtCardValue(handCard)
        )
          add({
            kind: "return",
            title: `${needed} points remain on your ${handCard.rank}. Return it to your hand before counting the debt.`,
            duration: 900,
            transfers: [{ card: handCard, source: "holding", target: "hand" }],
          });
        add({
          kind: "uncovered",
          title: `${needed} points cannot be covered. Move this card to debt.`,
          duration: 900,
          hand: state.hand.filter((face) => face.id !== handCard.id),
          remaining: state.remaining - needed,
          uncovered: state.uncovered + needed,
          debtCards: state.debtCards + 1,
          transfers: [{ card: handCard, source: "hand", target: "debt" }],
        });
        continue;
      }
      available.sort((a, b) => compareTableCards(a, b, needed, tableValue));
      const { face: tableCard, pile: pileId } = available[0];
      if (pileId === "reds" && state.redsQualified && !state.redsBroken)
        add({
          kind: "break",
          title: "Red threes open for reconciliation. Each is worth 5 points.",
          duration: 1600,
          activePile: "reds",
          redsBroken: true,
          transfers: state.reds.map((face) => ({
            card: face,
            source: "table",
            target: "table",
          })),
        });
      const availablePoints = tableValue(tableCard);
      const payment = Math.min(needed, availablePoints);
      const handRemainder = needed - payment;
      const tableRemainder = availablePoints - payment;
      const used = new Set(tableRemainder ? [] : [tableCard.id]);
      add({
        kind: "pair",
        title: `${payment} points reconciled${handRemainder ? ` · ${handRemainder} left on your ${handCard.rank}` : ""}.`,
        duration: 820,
        activePile: pileId,
        delta: payment,
        remaining: state.remaining - payment,
        reconciled: state.reconciled + payment,
        reconciledCards:
          state.reconciledCards +
          Number(!handRemainder) +
          Number(!tableRemainder),
        hand: handRemainder
          ? [...state.hand]
          : state.hand.filter((face) => face.id !== handCard.id),
        melds: removeTable(used),
        reds: state.reds.filter((face) => !used.has(face.id)),
        pointsLeft: {
          ...state.pointsLeft,
          [handCard.id]: handRemainder,
          [tableCard.id]: tableRemainder,
        },
        transfers: [
          {
            card: handCard,
            source: "hand",
            target: handRemainder ? "hand" : "reconciled",
            paired: true,
          },
          {
            card: tableCard,
            source: "table",
            target: tableRemainder ? "table" : "reconciled",
            paired: true,
          },
        ],
      });
    }
  }
  add({
    kind: "settled",
    title: state.uncovered
      ? `Hand settled. ${state.uncovered} points remain in debt.`
      : "Debt reconciled. Count books first, then the remaining cards.",
    duration: 1300,
    transfers: scoringHeldCards(state).map((face) => ({
      card: face,
      source: "holding",
      target: state.hand.some((handCard) => handCard.id === face.id)
        ? "hand"
        : "table",
    })),
  });
  for (const book of state.melds.filter((meld) => meld.complete))
    add({
      kind: "bonus",
      title: `${book.rank}’s ${book.dirty ? "dirty" : "clean"} book · +${book.bonus}.`,
      activePile: book.id,
      base: state.base + book.bonus,
      delta: book.bonus,
      lines: [
        ...state.lines,
        { label: `${book.rank}’s book`, points: book.bonus, type: "base" },
      ],
    });
  if (state.reds.length) {
    const redBonus = state.redsBroken ? 0 : scenario.reds.length * 300;
    add({
      kind: "bonus",
      title:
        redBonus === 0
          ? `${state.reds.length} qualified reds remain · no bonus or penalty. Count 5 points each next.`
          : `${state.reds.length} red 3s · +${redBonus} bonus. Count 5 card points each next.`,
      duration: 1500,
      activePile: "reds",
      base: state.base + redBonus,
      delta: redBonus,
      lines: [
        ...state.lines,
        {
          label: `${state.reds.length} red 3s${state.redsBroken ? " · bonus forfeited" : ""}`,
          points: redBonus,
          type: "base",
        },
      ],
    });
  }
  if (scenario.goingOut)
    add({
      kind: "bonus",
      title: "Going out first · +100.",
      base: state.base + scenario.goingOut,
      delta: scenario.goingOut,
      lines: [
        ...state.lines,
        { label: "Going out first", points: scenario.goingOut, type: "base" },
      ],
    });
  add({
    kind: "base",
    title: `Base ${state.base.toLocaleString()}. Now count the card values.`,
    duration: 1300,
  });
  if (state.uncovered)
    add({
      kind: "count",
      title: `Carry forward the ${state.uncovered}-point debt deduction.`,
      delta: -state.uncovered,
      cardValue: -state.uncovered,
      lines: [
        ...state.lines,
        { label: "Uncovered debt", points: -state.uncovered, type: "cards" },
      ],
    });
  const remainingCards = [
    ...state.melds.flatMap((meld) => meld.cards),
    ...state.reds,
  ];
  const groups = [50, 20, 10, 5]
    .map((value) => ({
      value,
      cards: remainingCards.filter((face) => tableValue(face) === value),
    }))
    .filter((group) => group.cards.length);
  const standard = new Set(
    groups.flatMap((group) => group.cards.map((face) => face.id)),
  );
  for (const face of remainingCards.filter((face) => !standard.has(face.id)))
    groups.push({ value: tableValue(face), cards: [face] });
  for (const group of groups) {
    const points = group.value * group.cards.length;
    const ids = new Set(group.cards.map((face) => face.id));
    const redCount = group.cards.filter((face) => face.redThree).length;
    add({
      kind: "count",
      title: `${group.cards.length} ${group.cards.length === 1 ? "card" : "cards"} × ${group.value} · +${points}${redCount ? ` (including ${redCount} red 3s at 5 each)` : ""}.`,
      duration: Math.max(1500, 850 + group.cards.length * 45),
      delta: points,
      cardValue: state.cardValue + points,
      melds: removeTable(ids),
      reds: state.reds.filter((face) => !ids.has(face.id)),
      transfers: group.cards.map((face) => ({
        card: face,
        source: "table",
        target: "count",
      })),
      lines: [
        ...state.lines,
        {
          label: `${group.cards.length} × ${group.value}${redCount ? ` · includes ${redCount} red 3s` : ""}`,
          points,
          type: "cards",
        },
      ],
    });
  }
  add({
    kind: "total",
    title: `${state.base.toLocaleString()} base ${state.cardValue < 0 ? "−" : "+"} ${Math.abs(state.cardValue).toLocaleString()} cards = ${(state.base + state.cardValue).toLocaleString()}.`,
    duration: 0,
  });
  return beats;
}
