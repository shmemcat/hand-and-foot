import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { command, GameApiError, getRoom, socketCredentials } from "../lib/api";
import type { Snapshot } from "../types";
import { Room } from "./Room";
import { TurnSoundProvider } from "../context/TurnSoundContext";
import {
  DRAW_FLIGHT_MS,
  DRAW_STAGGER_MS,
  RED_REPLACEMENT_MS,
} from "../hooks/useDrawMotion";
import { MELD_FLIGHT_MS } from "../hooks/useMeldMotion";
import { DISCARD_FLIGHT_MS, GOING_OUT_PAUSE_MS } from "../hooks/useTableMotion";
import party from "party-js";
import { ENDING_EXAMPLES, endingSnapshot } from "../test/fixtures/endings";
import { profileIcons } from "../lib/profileIconData";

vi.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: null }) }));
const cardSettings = vi.hoisted(() => ({ cardBack: "single-leaves", displayMode: "uniform" }));
vi.mock("../context/CardBackContext", () => ({ useCardBack: () => cardSettings }));
const sound = vi.hoisted(() => ({ play: vi.fn() }));
vi.mock("../context/SoundContext", () => ({
  useSound: () => sound,
}));
const ioMock = vi.hoisted(() =>
  vi.fn(
    (
      _ns?: string,
      _opts?: {
        auth?: (done: (data: Record<string, unknown>) => void) => void;
      },
    ) => ({
      on: vi.fn(),
      emit: vi.fn(),
      disconnect: vi.fn(),
      connect: vi.fn(),
      active: true,
    }),
  ),
);
vi.mock("socket.io-client", () => ({
  io: ioMock,
}));
vi.mock("party-js", () => ({
  default: { confetti: vi.fn(), variation: { range: () => 90 } },
}));
vi.mock("../lib/api", async (original) => ({
  ...(await original<typeof import("../lib/api")>()),
  getRoom: vi.fn(),
  command: vi.fn(),
  socketCredentials: vi.fn().mockResolvedValue({ csrf: "test" }),
}));

function fixture(): Snapshot {
  return {
    code: "REVIEW",
    revision: 1,
    token: "turn-1",
    status: "playing",
    capacity: 2,
    scoringMode: "individual",
    playMode: "practice",
    viewerId: "you",
    hostId: "you",
    actorId: "you",
    dealerId: "bot",
    players: ["You", "Poppy"].map((name, team) => ({
      id: team ? "bot" : "you",
      name,
      team,
      bot: team === 1,
      handCount: 11,
      footCount: 11,
      inFoot: false,
      chosen: true,
      redThrees: [],
      ready: false,
      away: false,
    })),
    sides: ["You", "Poppy"].map((name, id) => ({
      id,
      name,
      score: 0,
      opened: false,
      melds: [],
      clean: 0,
      dirty: 0,
      opening: 50,
    })),
    decks: 3,
    drawCount: 2,
    round: 1,
    targetScore: 10000,
    phase: "draw",
    hand: ["clubs", "hearts", "spades"].map((suit) => ({
      id: `ace-${suit}`,
      rank: "A",
      suit,
      value: 20,
      wild: false,
      redThree: false,
    })),
    footPreview: null,
    footTop: {
      id: "foot-top",
      rank: "10",
      suit: "diamonds",
      value: 10,
      wild: false,
      redThree: false,
    },
    discard: null,
    discardCount: 0,
    stockCount: 100,
    history: [],
    winners: [],
    message: "Your turn",
    ruleset: "family",
    scoring: null,
  };
}
function openRoom(withTurnSound = false) {
  render(
    <MemoryRouter initialEntries={["/room/REVIEW"]}>
      <Routes>
        <Route
          path="/room/:code"
          element={
            withTurnSound ? (
              <TurnSoundProvider>
                <Room />
              </TurnSoundProvider>
            ) : (
              <Room />
            )
          }
        />
      </Routes>
    </MemoryRouter>,
  );
}

it.each(["choose", "draw", "scoring", "round_over", "finished"] as const)("watches an in-progress invite during %s without a private hand, saved seat, or ready commands", async phase => {
  const snapshot: Snapshot = { ...fixture(), phase, playMode: "online", spectating: true, viewerId: "", hand: [], footTop: null,
    turnPresentation: { id: "next-turn", ready: [], complete: false } };
  localStorage.removeItem("handandfoot.room.v1");
  vi.mocked(command).mockClear();
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  expect((await screen.findAllByText(/Watching ·/)).length).toBeGreaterThan(0);
  expect(screen.queryByRole("region", { name: "Your private hand" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Next Round" })).toBeNull();
  expect(localStorage.getItem("handandfoot.room.v1")).toBeNull();
  expect(command).not.toHaveBeenCalled();
});

it.each([0, 1, 3])(
  "uses the correct card count wording for %s cards",
  async (count) => {
    const snapshot = fixture();
    snapshot.hand = snapshot.hand.slice(0, count);
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    openRoom();
    const hand = within(
      await screen.findByRole("region", { name: "Your private hand" }),
    );
    expect(
      hand.getByText(`${count} ${count === 1 ? "card" : "cards"}`, {
        exact: true,
      }),
    ).toBeTruthy();
  },
);

function partnershipFixture(capacity = 6): Snapshot {
  const snapshot = fixture();
  const names =
    capacity === 6
      ? ["You", "Maya", "Riley", "Alex", "Sam", "Jordan"]
      : ["You", "Maya", "Alex", "Sam"];
  const sideCount = capacity / 2;
  snapshot.capacity = capacity;
  snapshot.scoringMode = "partnership";
  snapshot.phase = "play";
  snapshot.dealerId = "sam";
  snapshot.players = names.map((name, index) => ({
    ...snapshot.players[0],
    id: name.toLowerCase(),
    name,
    team: index % sideCount,
    bot: index > 0,
    redThrees: [],
  }));
  snapshot.sides = Array.from({ length: sideCount }, (_, id) => ({
    ...snapshot.sides[0],
    id,
    name: snapshot.players
      .filter((player) => player.team === id)
      .map((player) => player.name)
      .join(" & "),
    score: 1250 - id * 100,
    opened: true,
    melds: [],
  }));
  snapshot.sides[0].melds = [
    { id: "your-kings", creator: "you", rank: "K", count: 3 },
    { id: "partner-aces", creator: "alex", rank: "A", count: 3 },
    { id: "partner-book", creator: "alex", rank: "9", count: 7 },
  ].map(({ id, creator, rank, count }) => ({
    id,
    creator,
    rank,
    kind: "set",
    complete: count >= 7,
    dirty: false,
    bonus: count >= 7 ? 500 : 0,
    cards: Array.from({ length: count }, (_, i) => ({
      ...snapshot.hand[0],
      id: `${id}-${i}`,
      rank,
    })),
  }));
  const red = (id: string) => ({
    ...snapshot.hand[0],
    id,
    rank: "3",
    suit: "hearts",
    redThree: true,
    value: -300,
  });
  snapshot.players[0].redThrees = [red("your-red")];
  snapshot.players[sideCount].redThrees = [
    red("partner-red-1"),
    red("partner-red-2"),
  ];
  return snapshot;
}

it.each([4, 6])(
  "combines both partners' piles and red threes into one board for %i players",
  async (capacity) => {
    const snapshot = partnershipFixture(capacity);
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    openRoom();
    const board = await screen.findByRole("region", { name: "Your board" });
    const nav = screen.getByRole("navigation", { name: "Team boards" });
    expect(within(nav).getAllByRole("button")).toHaveLength(capacity / 2);
    expect(nav.querySelectorAll(".board-player-score")).toHaveLength(
      capacity / 2,
    );
    expect(nav.querySelector('[aria-current="step"]')?.textContent).toBe("You");
    expect(
      nav.querySelector('[data-player-id="sam"] .dealer-marker'),
    ).not.toBeNull();
    expect(board.querySelectorAll(".player-lane")).toHaveLength(1);
    expect(board.querySelector(".lane-heading")).toBeNull();
    expect(board.querySelectorAll(".meld-pile")).toHaveLength(3);
    expect(
      within(board).getAllByRole("group", { name: "Completed books" }),
    ).toHaveLength(1);
    expect(
      within(board).getAllByRole("group", { name: "Open piles" }),
    ).toHaveLength(1);
    const reds = within(
      within(board).getByRole("group", { name: "Completed books" }),
    ).getByRole("group", { name: "Red threes" });
    expect(reds.querySelectorAll(".card")).toHaveLength(3);
    expect(
      within(board).getAllByRole("group", { name: "Red threes" }),
    ).toHaveLength(1);
    const hand = within(
      screen.getByRole("region", { name: "Your private hand" }),
    );
    fireEvent.click(hand.getByRole("button", { name: "A of clubs" }));
    expect(
      board.querySelector('[data-meld-id="partner-aces"].legal-target'),
    ).not.toBeNull();
    fireEvent.click(
      within(board).getByRole("button", {
        name: "Add selected cards to A’s",
      }),
    );
    expect(command).not.toHaveBeenCalled();
    expect(
      screen.getByRole("group", { name: "Staged draft" }).textContent,
    ).toContain("1");
  },
);

it("moves the turn outline between individual partners without rearranging their shared board", async () => {
  vi.useFakeTimers();
  const snapshot = partnershipFixture();
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  await act(async () => openRoom());
  const nav = screen.getByRole("navigation", { name: "Team boards" });
  const names = [...nav.querySelectorAll("[data-player-id]")].map((el) =>
    el.getAttribute("data-player-id"),
  );
  const next = {
    ...snapshot,
    revision: 2,
    token: "partner-turn",
    actorId: "alex",
  };
  vi.mocked(getRoom).mockResolvedValue(next);
  await act(async () => vi.advanceTimersByTime(3000));
  expect(
    nav.querySelector('[aria-current="step"]')?.getAttribute("data-player-id"),
  ).toBe("alex");
  expect(
    [...nav.querySelectorAll("[data-player-id]")].map((el) =>
      el.getAttribute("data-player-id"),
    ),
  ).toEqual(names);
  expect(
    screen
      .getByRole("region", { name: "Your board" })
      .querySelectorAll(".player-lane"),
  ).toHaveLength(1);
  const other = within(nav).getByRole("button", {
    name: /^View Maya & Sam’s board/,
  });
  fireEvent.click(other);
  expect(other.getAttribute("aria-pressed")).toBe("true");
  expect(
    nav.querySelector('[aria-current="step"]')?.getAttribute("data-player-id"),
  ).toBe("alex");
  expect(
    screen.getByRole("region", { name: "Maya & Sam’s board" }),
  ).toBeTruthy();
  expect(screen.getByRole("region", { name: "Maya’s hand" })).toBeTruthy();
  const after = { ...next, revision: 3, token: "sam-turn", actorId: "sam" };
  vi.mocked(getRoom).mockResolvedValue(after);
  await act(async () => vi.advanceTimersByTime(3000));
  expect(
    nav.querySelector('[aria-current="step"]')?.getAttribute("data-player-id"),
  ).toBe("sam");
  expect(
    nav.querySelector('[data-player-id="sam"] .dealer-marker'),
  ).not.toBeNull();
  fireEvent.click(screen.getByRole("checkbox", { name: "Follow turn" }));
  fireEvent.click(
    within(nav).getByRole("button", { name: /^View You & Alex’s board/ }),
  );
  expect(screen.getByRole("region", { name: "Your board" })).toBeTruthy();
  expect(
    nav.querySelector('[aria-current="step"]')?.getAttribute("data-player-id"),
  ).toBe("sam");
  fireEvent.click(screen.getByRole("checkbox", { name: "Follow turn" }));
  expect(
    screen.getByRole("region", { name: "Maya & Sam’s board" }),
  ).toBeTruthy();
  expect(command).not.toHaveBeenCalled();
});

it("lands a partner's red-three play in the team's combined pile", async () => {
  vi.useFakeTimers();
  const snapshot = partnershipFixture();
  snapshot.actorId = "alex";
  const partner = snapshot.players.find((player) => player.id === "alex")!;
  const incomingRed = partner.redThrees.pop()!;
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  await act(async () => openRoom());
  const next = {
    ...snapshot,
    revision: 2,
    token: "partner-red",
    players: snapshot.players.map((player) =>
      player.id === "alex"
        ? { ...player, redThrees: [...player.redThrees, incomingRed] }
        : player,
    ),
  };
  vi.mocked(getRoom).mockResolvedValue(next);
  await act(async () => vi.advanceTimersByTime(3000));
  const reds = screen.getByRole("group", { name: "Red threes" });
  expect(reds.querySelectorAll(".card")).toHaveLength(3);
  expect(document.querySelectorAll(".meld-card-flight")).toHaveLength(1);
  expect(
    reds
      .querySelector('[data-meld-hidden="true"]')
      ?.getAttribute("data-card-id"),
  ).toBe(incomingRed.id);
  await act(async () => vi.advanceTimersByTime(MELD_FLIGHT_MS));
  expect(document.querySelector(".meld-flight-layer")).toBeNull();
  expect(reds.querySelector('[data-meld-hidden="true"]')).toBeNull();
  expect(reds.querySelectorAll(".card")).toHaveLength(3);
});

// Keep each scoring and navigation path; detailed counting is covered by useLiveScoring.
it.each([
  ["individual", "practice", false, 0, false, "before"],
  ["partnership", "practice", false, 1, false, "before"],
  ["individual", "online", false, 1, false, "before"],
  ["partnership", "online", false, 0, false, "before"],
  ["individual", "practice", true, 1, false, "before"],
  ["partnership", "online", true, 0, true, "before"],
  ["individual", "online", false, 0, true, "before"],
  ["partnership", "practice", false, 1, true, "before"],
  ["individual", "online", false, 1, false, "during-flight"],
  ["partnership", "online", false, 1, true, "during-pause"],
  ["partnership", "online", false, 1, false, "during-flight-arrow"],
  ["individual", "online", false, 1, true, "during-pause-arrow"],
] as const)(
  "animates %s %s scoring after another player goes out (skip: %s, viewed team: %s, missed scoring: %s, navigation: %s)",
  async (
    scoringMode,
    playMode,
    skipAnimation,
    viewedTeam,
    missedScoring,
    navigation,
  ) => {
    vi.useFakeTimers();
    vi.mocked(window.matchMedia).mockImplementation(
      (query) =>
        ({
          matches: query === "(min-width: 769px)",
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
        }) as unknown as MediaQueryList,
    );
    const source =
      scoringMode === "partnership" ? partnershipFixture() : fixture();
    source.playMode = playMode;
    source.phase = "scoring";
    source.actorId = null;
    const opponent = source.players.find((player) => player.team === 1)!;
    source.discardFaceDown = true;
    source.tableEvents = [
      {
        id: "opponent-goes-out",
        kind: "discard",
        playerId: opponent.id,
        count: 1,
        card: null,
        faceDown: true,
      },
    ];
    source.hand = source.hand.slice(0, 1);
    source.scoringFoot = [];
    source.footTop = null;
    source.players = source.players.map((player) => ({
      ...player,
      inFoot: true,
      footCount: 0,
      handCount: player.id === source.viewerId ? source.hand.length : 0,
    }));
    source.sides[0].opened = true;
    source.sides[0].melds = [];
    source.players[0].redThrees = Array.from({ length: 3 }, (_, i) => ({
      ...source.hand[0],
      id: `red-${i}`,
      rank: "3",
      suit: "hearts",
      redThree: true,
      value: -300,
    }));
    if (scoringMode === "partnership") {
      const partner = source.players.find(
        (player) => player.team === 0 && player.id !== source.viewerId,
      )!;
      partner.redThrees = source.players[0].redThrees.splice(1);
    }
    const reds = source.players
      .filter((player) => player.team === 0)
      .flatMap((player) => player.redThrees);
    source.scoring = {
      team: 0,
      debt: 20,
      remaining: 20,
      canceled: [],
      usedPiles: [],
      broken: [],
      confirmed: false,
      revision: 0,
      reason: "Poppy went out.",
      confirmedSides: [],
      debtBreakdown: [],
      redThreeQualified: true,
      options: [
        {
          id: "reds:0",
          label: "Red threes",
          points: 15,
          bonusAtRisk: 900,
          cardIds: reds.map((card) => card.id),
          redThree: true,
        },
      ],
      score: {
        team: 0,
        cards: 15,
        debt: 20,
        redThrees: 900,
        redCredit: 0,
        books: 0,
        goingOut: 0,
        total: 895,
        canceled: [],
        lostBooks: 0,
        broken: [],
        uncovered: 20,
      },
    };
    const before: Snapshot = {
      ...source,
      phase: "play",
      scoring: null,
      actorId: opponent.id,
      discardFaceDown: false,
      tableEvents: [],
    };
    vi.mocked(getRoom).mockResolvedValue(before);
    const paid = {
      ...source,
      revision: 2,
      token: "paid",
      scoring: {
        ...source.scoring,
        revision: 1,
        remaining: 5,
        canceled: reds.map((card) => card.id),
        usedPiles: ["reds:0"],
        options: [],
        score: {
          ...source.scoring.score,
          total: -5,
          redThrees: 0,
          redCredit: 15,
          cards: 0,
          canceled: reds.map((card) => card.id),
          uncovered: 5,
        },
      },
    };
    const result: Snapshot = {
      ...paid,
      revision: 3,
      phase: "round_over",
      scoring: null,
      players: paid.players.map((player) => ({
        ...player,
        roundCards: player.id === source.viewerId ? source.hand : [],
      })),
      history: [
        {
          round: source.round,
          reason: source.scoring.reason,
          scores: [paid.scoring.score],
        },
      ],
      sides: paid.sides.map((side) => ({
        ...side,
        score: side.score + (side.id === 0 ? paid.scoring.score.total : 0),
      })),
    };
    vi.mocked(command).mockResolvedValueOnce(paid).mockResolvedValue(result);
    openRoom();
    await act(async () => {});
    const destination = within(
      screen.getByRole("navigation", {
        name: scoringMode === "individual" ? "Player boards" : "Team boards",
      }),
    ).getAllByRole("button")[viewedTeam];
    if (destination.getAttribute("aria-pressed") !== "true")
      fireEvent.click(destination);
    vi.mocked(getRoom).mockResolvedValue(missedScoring ? result : source);
    await act(async () => vi.advanceTimersByTime(3000));
    expect(command).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
    const switchToOwnBoard = () => {
      fireEvent.click(
        navigation.endsWith("-arrow")
          ? screen.getByRole("button", { name: "Previous board" })
          : within(
              screen.getByRole("navigation", {
                name:
                  scoringMode === "individual"
                    ? "Player boards"
                    : "Team boards",
              }),
            ).getAllByRole("button")[0],
      );
      expect(screen.getByRole("region", { name: "Your board" })).toBeTruthy();
    };
    if (navigation.startsWith("during-flight")) switchToOwnBoard();
    await act(async () => vi.advanceTimersByTime(DISCARD_FLIGHT_MS));
    if (navigation.startsWith("during-pause")) switchToOwnBoard();
    expect(command).not.toHaveBeenCalled();
    expect(document.querySelector(".live-scoring")).toBeNull();
    await act(async () => vi.advanceTimersByTime(GOING_OUT_PAUSE_MS));
    expect(
      screen.getByRole("group", { name: "Running round score" }),
    ).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText("Your debt is covered.")).toBeNull();
    expect(
      screen.queryByRole("button", {
        name: /Pause count|Confirm score|Cover automatically|cover debt|Use this pile/,
      }),
    ).toBeNull();
    expect(
      screen
        .getByRole("button", { name: "Skip animation" })
        .closest(".hand-heading"),
    ).not.toBeNull();
    if (missedScoring) expect(command).not.toHaveBeenCalled();
    else {
      expect(command).toHaveBeenNthCalledWith(1, source, "score_auto", {});
      expect(command).toHaveBeenLastCalledWith(paid, "score_confirm", {});
      expect(command).toHaveBeenCalledTimes(2);
    }
    await act(async () => vi.advanceTimersByTime(1200));
    expect(
      screen.getByText(
        "Red threes open for reconciliation. Each is worth 5 points.",
      ),
    ).toBeTruthy();
    expect(command).toHaveBeenCalledTimes(missedScoring ? 0 : 2);
    fireEvent.click(screen.getByRole("button", { name: "Next board" }));
    if (skipAnimation) {
      fireEvent.click(screen.getByRole("button", { name: "Skip animation" }));
      await act(async () => {});
      expect(screen.getByRole("dialog", { name: "Score sheet" })).toBeTruthy();
      expect(
        screen.queryByRole("button", { name: "Skip animation" }),
      ).toBeNull();
      expect(
        screen.queryByRole("group", { name: "Running round score" }),
      ).toBeNull();
    }
    for (
      let step = 0;
      step < 40 && !screen.queryByRole("dialog", { name: "Score sheet" });
      step++
    )
      await act(async () => vi.advanceTimersByTime(2000));
    expect(screen.getByRole("dialog", { name: "Score sheet" })).toBeTruthy();
    if (!missedScoring)
      expect(command).toHaveBeenLastCalledWith(paid, "score_confirm", {});
    expect(command).toHaveBeenCalledTimes(missedScoring ? 0 : 2);
    fireEvent.click(screen.getByRole("button", { name: "Hide results" }));
    expect(screen.queryByRole("dialog", { name: "Score sheet" })).toBeNull();
    expect(document.querySelector(".live-scoring")).toBeNull();
    expect(
      screen.queryByRole("group", { name: "Running round score" }),
    ).toBeNull();
    expect(document.querySelector(".turn-message")?.textContent).toBe(
      "End of round board state",
    );
    fireEvent.click(screen.getByRole("button", { name: "View your board" }));
    expect(
      screen
        .getByRole("region", { name: "Your Cards" })
        .querySelectorAll(".hand-card"),
    ).toHaveLength(source.hand.length);
    expect(
      screen
        .getByRole("button", { name: "Red threes, 3 cards" })
        .classList.contains("indexed-stack"),
    ).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Show results" }));
    expect(screen.getByRole("dialog", { name: "Score sheet" })).toBeTruthy();
    await act(async () => vi.advanceTimersByTime(6000));
    expect(command).toHaveBeenCalledTimes(missedScoring ? 0 : 2);
  },
);

it.each(["individual", "partnership"] as const)(
  "automatically retries debt settlement for online %s scoring without showing choices",
  async (scoringMode) => {
    vi.useFakeTimers();
    const source = fixture();
    source.playMode = "online";
    source.scoringMode = scoringMode;
    source.phase = "scoring";
    const score = {
      team: 0,
      cards: 60,
      debt: 20,
      redThrees: 0,
      redCredit: 0,
      books: 0,
      goingOut: 0,
      total: 40,
      canceled: [],
      lostBooks: 0,
      broken: [],
      uncovered: 20,
    };
    source.scoring = {
      team: 0,
      debt: 20,
      remaining: 20,
      canceled: [],
      usedPiles: [],
      broken: [],
      confirmed: false,
      revision: 0,
      reason: "The stack ran out.",
      confirmedSides: [],
      debtBreakdown: [],
      score,
      options: [
        {
          id: "open-aces",
          label: "Aces",
          points: 60,
          bonusAtRisk: 0,
          cardIds: source.hand.map((card) => card.id),
          redThree: false,
        },
      ],
    };
    const paid = {
      ...source,
      revision: 2,
      scoring: {
        ...source.scoring,
        revision: 1,
        remaining: 0,
        options: [],
        usedPiles: ["open-aces"],
      },
    };
    const result: Snapshot = {
      ...paid,
      revision: 3,
      phase: "round_over",
      scoring: null,
      history: [
        { round: source.round, reason: source.scoring.reason, scores: [score] },
      ],
    };
    vi.mocked(getRoom).mockResolvedValue(source);
    vi.mocked(command)
      .mockRejectedValueOnce(new Error("Reconnecting to the table…"))
      .mockResolvedValueOnce(paid)
      .mockResolvedValue(result);
    openRoom();
    await act(async () => {});
    expect(command).toHaveBeenCalledExactlyOnceWith(source, "score_auto", {});
    expect(
      screen.queryByRole("button", {
        name: /Cover automatically|Use this pile|cover debt|confirm.*score/i,
      }),
    ).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(
      screen.getByRole("group", { name: "Running round score" }),
    ).toBeTruthy();
    await act(async () => vi.advanceTimersByTime(1499));
    expect(command).toHaveBeenCalledTimes(1);
    await act(async () => vi.advanceTimersByTime(1));
    expect(command).toHaveBeenCalledTimes(3);
    expect(command).toHaveBeenNthCalledWith(2, source, "score_auto", {});
    expect(command).toHaveBeenLastCalledWith(paid, "score_confirm", {});
    expect(screen.queryByRole("dialog", { name: "Score sheet" })).toBeNull();
    for (
      let step = 0;
      step < 40 && !screen.queryByRole("dialog", { name: "Score sheet" });
      step++
    )
      await act(async () => vi.advanceTimersByTime(2000));
    expect(screen.getByRole("dialog", { name: "Score sheet" })).toBeTruthy();
  },
);

it.each(["round-partners", "game-partners"])(
  "automatically submits a settled %s score and retries a failed request",
  async (id) => {
    vi.useFakeTimers();
    const result = endingSnapshot(
      ENDING_EXAMPLES.find((item) => item.id === id)!,
    );
    result.code = "REVIEW";
    const score = result.history.at(-1)!.scores[0];
    const source: Snapshot = {
      ...result,
      phase: "scoring",
      scoring: {
        team: 0,
        debt: 0,
        remaining: 0,
        canceled: [],
        usedPiles: [],
        broken: [],
        confirmed: false,
        revision: 0,
        reason: result.message,
        confirmedSides: [],
        debtBreakdown: [],
        options: [],
        score,
      },
    };
    vi.mocked(getRoom).mockResolvedValue(source);
    vi.mocked(command)
      .mockRejectedValueOnce(new Error("Reconnecting to the table…"))
      .mockResolvedValue(result);
    openRoom();
    await act(async () => {});
    expect(command).toHaveBeenCalledExactlyOnceWith(
      source,
      "score_confirm",
      {},
    );
    expect(
      screen.queryByRole("button", { name: /confirm.*score/i }),
    ).toBeNull();
    expect(screen.queryByRole("dialog", { name: "Score sheet" })).toBeNull();
    await act(async () => vi.advanceTimersByTime(1499));
    expect(command).toHaveBeenCalledTimes(1);
    await act(async () => vi.advanceTimersByTime(1));
    expect(command).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("dialog", { name: "Score sheet" })).toBeNull();
    expect(screen.queryByText("Your debt is covered.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Skip animation" }));
    expect(screen.getByRole("dialog", { name: "Score sheet" })).toBeTruthy();
  },
);

it.each(["confirmed", "round_over", "advanced"] as const)(
  "handles partnership auto-settlement 409 STALE_STATE cleanly when refresh returns %s",
  async (outcome) => {
    vi.useFakeTimers();
    const source = partnershipFixture(4);
    source.playMode = "online";
    source.phase = "scoring";
    source.actorId = null;
    const score = {
      team: 0,
      cards: 60,
      debt: 20,
      redThrees: 0,
      redCredit: 0,
      books: 500,
      goingOut: 0,
      total: 540,
      canceled: [],
      lostBooks: 0,
      broken: [],
      uncovered: 20,
    };
    source.scoring = {
      team: 0,
      debt: 20,
      remaining: 20,
      canceled: [],
      usedPiles: [],
      broken: [],
      confirmed: false,
      revision: 0,
      reason: "Maya went out.",
      confirmedSides: [],
      debtBreakdown: [],
      score,
      options: [
        {
          id: "open-aces",
          label: "Aces",
          points: 60,
          bonusAtRisk: 0,
          cardIds: source.hand.map((card) => card.id),
          redThree: false,
        },
      ],
    };
    const paid: Snapshot = {
      ...source,
      revision: 2,
      token: "paid",
      scoring: {
        ...source.scoring,
        revision: 1,
        remaining: 0,
        options: [],
        usedPiles: ["open-aces"],
      },
    };
    const confirmed: Snapshot = {
      ...paid,
      revision: 3,
      token: "confirmed",
      scoring: {
        ...paid.scoring!,
        revision: 2,
        confirmed: true,
        confirmedSides: [0],
      },
    };
    const result: Snapshot = {
      ...confirmed,
      revision: 4,
      token: "round-over",
      phase: "round_over",
      scoring: null,
      history: [
        {
          round: source.round,
          reason: source.scoring.reason,
          scores: [score],
        },
      ],
    };
    const staleError = new GameApiError(
      "The table has moved on. Your cards are safe; refresh the view and try again.",
      409,
      "STALE_STATE",
    );
    const refreshed =
      outcome === "confirmed"
        ? confirmed
        : outcome === "round_over"
          ? result
          : paid;
    vi.mocked(getRoom)
      .mockResolvedValueOnce(source)
      .mockResolvedValue(refreshed);
    if (outcome === "advanced") {
      vi.mocked(command)
        .mockRejectedValueOnce(staleError)
        .mockResolvedValueOnce(result);
    } else {
      vi.mocked(command).mockRejectedValueOnce(staleError);
    }
    openRoom();
    await act(async () => {});
    expect(command).toHaveBeenNthCalledWith(1, source, "score_auto", {});
    expect(screen.queryByRole("alert")).toBeNull();
    if (outcome === "advanced") {
      expect(command).toHaveBeenNthCalledWith(2, paid, "score_confirm", {});
      expect(command).toHaveBeenCalledTimes(2);
    } else {
      expect(command).toHaveBeenCalledTimes(1);
    }
    if (outcome === "confirmed") {
      vi.mocked(getRoom).mockResolvedValue(result);
      await act(async () => vi.advanceTimersByTime(3000));
      expect(screen.queryByRole("alert")).toBeNull();
      for (
        let step = 0;
        step < 40 && !screen.queryByRole("dialog", { name: "Score sheet" });
        step++
      )
        await act(async () => vi.advanceTimersByTime(2000));
    } else {
      fireEvent.click(screen.getByRole("button", { name: "Skip animation" }));
    }
    const sheet = screen.getByRole("dialog", { name: "Score sheet" });
    expect(within(sheet).queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(command).toHaveBeenCalledTimes(outcome === "advanced" ? 2 : 1);

    // Genuine manual-action errors inside RoundScoreSheet still surface.
    vi.mocked(command).mockRejectedValueOnce(staleError);
    fireEvent.click(within(sheet).getByRole("button", { name: "Next Round" }));
    await act(async () => {});
    expect(within(sheet).getByRole("alert").textContent).toContain(
      "The table has moved on.",
    );
  },
);

it("clears a non-stale auto-settlement error once refresh shows the partner already confirmed", async () => {
  vi.useFakeTimers();
  const source = partnershipFixture(4);
  source.playMode = "online";
  source.phase = "scoring";
  source.actorId = null;
  const score = {
    team: 0,
    cards: 0,
    debt: 0,
    redThrees: 0,
    redCredit: 0,
    books: 500,
    goingOut: 100,
    total: 600,
    canceled: [],
    lostBooks: 0,
    broken: [],
    uncovered: 0,
  };
  source.scoring = {
    team: 0,
    debt: 0,
    remaining: 0,
    canceled: [],
    usedPiles: [],
    broken: [],
    confirmed: false,
    revision: 0,
    reason: "You went out.",
    confirmedSides: [],
    debtBreakdown: [],
    score,
    options: [],
  };
  const result: Snapshot = {
    ...source,
    revision: 2,
    token: "round-over",
    phase: "round_over",
    scoring: null,
    history: [
      { round: source.round, reason: source.scoring.reason, scores: [score] },
    ],
  };
  vi.mocked(getRoom).mockResolvedValueOnce(source).mockResolvedValue(result);
  vi.mocked(command).mockRejectedValueOnce(
    new Error("Reconnecting to the table…"),
  );
  openRoom();
  await act(async () => {});
  expect(command).toHaveBeenCalledExactlyOnceWith(source, "score_confirm", {});
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Skip animation" }));
  const sheet = screen.getByRole("dialog", { name: "Score sheet" });
  expect(within(sheet).queryByRole("alert")).toBeNull();
});

it("automatically confirms round 1 scoring again after an in-place rematch", async () => {
  vi.useFakeTimers();
  const base = fixture();
  base.playMode = "online";
  base.hostId = base.viewerId;
  const roundScore = {
    team: 0,
    cards: 0,
    debt: 0,
    redThrees: 0,
    redCredit: 0,
    books: 500,
    goingOut: 100,
    total: 600,
    canceled: [],
    lostBooks: 0,
    broken: [],
    uncovered: 0,
  };
  const makeScoring = (revision: number, dealId: string): Snapshot => ({
    ...base,
    revision,
    token: `scoring-${dealId}`,
    round: 1,
    phase: "scoring",
    actorId: null,
    hand: [],
    footTop: null,
    opening: { id: dealId, ready: [base.viewerId], complete: true },
    players: base.players.map((player) => ({
      ...player,
      inFoot: true,
      handCount: 0,
      footCount: 0,
    })),
    scoring: {
      team: 0,
      debt: 0,
      remaining: 0,
      canceled: [],
      usedPiles: [],
      broken: [],
      confirmed: false,
      revision: 0,
      reason: "You went out.",
      confirmedSides: [],
      debtBreakdown: [],
      options: [],
      score: roundScore,
    },
  });
  const match1Scoring = makeScoring(1, "deal-1");
  const match1Finished: Snapshot = {
    ...match1Scoring,
    revision: 2,
    token: "finished-1",
    phase: "finished",
    scoring: null,
    winners: [0],
    history: [{ round: 1, reason: "You went out.", scores: [roundScore] }],
  };
  const match2Draw: Snapshot = {
    ...base,
    revision: 3,
    token: "match-2-draw",
    round: 1,
    phase: "draw",
    opening: { id: "deal-2", ready: [base.viewerId], complete: true },
    scoring: null,
  };
  const match2Scoring = makeScoring(4, "deal-2");
  const match2Confirmed: Snapshot = {
    ...match2Scoring,
    revision: 5,
    token: "confirmed-2",
    scoring: { ...match2Scoring.scoring!, confirmed: true },
  };
  const match3Scoring = makeScoring(6, "deal-3");
  const match3RoundOver: Snapshot = {
    ...match3Scoring,
    revision: 7,
    token: "round-over-3",
    phase: "round_over",
    scoring: null,
    history: [{ round: 1, reason: "You went out.", scores: [roundScore] }],
  };

  vi.mocked(getRoom).mockResolvedValue(match1Scoring);
  vi.mocked(command)
    .mockResolvedValueOnce(match1Finished)
    .mockResolvedValueOnce(match2Draw)
    .mockResolvedValueOnce(match2Confirmed)
    .mockResolvedValueOnce(match3RoundOver);

  openRoom();
  await act(async () => {});
  expect(command).toHaveBeenCalledExactlyOnceWith(
    match1Scoring,
    "score_confirm",
    {},
  );
  fireEvent.click(screen.getByRole("button", { name: "Skip animation" }));
  const dialog = screen.getByRole("dialog", { name: "Score sheet" });

  vi.mocked(getRoom).mockResolvedValue(match2Draw);
  fireEvent.click(within(dialog).getByRole("button", { name: "Play Again" }));
  await act(async () => vi.advanceTimersByTime(240));
  expect(command).toHaveBeenNthCalledWith(2, match1Finished, "rematch", {});

  vi.mocked(getRoom).mockResolvedValue(match2Scoring);
  await act(async () => vi.advanceTimersByTime(3000));
  expect(command).toHaveBeenNthCalledWith(
    3,
    match2Scoring,
    "score_confirm",
    {},
  );
  expect(command).toHaveBeenCalledTimes(3);

  // Even without leaving phase: "scoring", a new opening.id still triggers settlement.
  vi.mocked(getRoom).mockResolvedValue(match3Scoring);
  await act(async () => vi.advanceTimersByTime(3000));
  expect(command).toHaveBeenNthCalledWith(
    4,
    match3Scoring,
    "score_confirm",
    {},
  );
  expect(command).toHaveBeenCalledTimes(4);
  fireEvent.click(screen.getByRole("button", { name: "Skip animation" }));
  expect(screen.getByRole("dialog", { name: "Score sheet" })).toBeTruthy();
});

it.each([
  [50, 0, "9", 3, "4", 4],
  [90, 3001, "A", 3, "10", 3],
  [120, 6000, "A", 3, "10", 6],
] as const)(
  "requires %s opening points across the whole draft before submitting",
  async (minimum, score, firstRank, firstCount, secondRank, secondCount) => {
    const snapshot = fixture();
    snapshot.phase = "play";
    snapshot.sides[0].score = score;
    snapshot.sides[0].opening = minimum;
    const cards = (rank: string, count: number) =>
      Array.from({ length: count }, (_, index) => ({
        ...snapshot.hand[0],
        id: `${rank}-${index}`,
        rank,
        value: rank === "A" ? 20 : rank === "4" ? 5 : 10,
      }));
    const first = cards(firstRank, firstCount);
    const second = cards(secondRank, secondCount);
    snapshot.hand = [...first, ...second, ...cards("K", 1)];
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    vi.mocked(command).mockResolvedValue({ ...snapshot, revision: 2 });
    openRoom();
    const hand = within(
      await screen.findByRole("region", { name: "Your private hand" }),
    );
    function stageRank(rank: string) {
      for (const card of hand.getAllByRole("button", {
        name: `${rank} of clubs`,
      }))
        fireEvent.click(card);
      fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
    }
    expect(screen.queryByRole("tooltip")).toBeNull();
    stageRank(firstRank);
    const play = screen.getByRole("button", {
      name: "Play draft",
    }) as HTMLButtonElement;
    expect(play.disabled).toBe(true);
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.click(play);
    const playControl = screen.getByRole("group", { name: "Play draft" });
    fireEvent.mouseEnter(playControl);
    expect(screen.getByRole("tooltip").textContent).toBe(
      `Meld must be greater than or equal to ${minimum} points`,
    );
    fireEvent.mouseLeave(playControl);
    expect(screen.queryByRole("tooltip")).toBeNull();
    expect(command).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Clear draft" }));
    expect(
      (screen.getByRole("button", { name: "Play draft" }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    stageRank(firstRank);
    stageRank(secondRank);
    const complete = screen.getByRole("button", {
      name: "Play draft",
    }) as HTMLButtonElement;
    expect(complete.disabled).toBe(false);
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.click(complete);
    await waitFor(() =>
      expect(command).toHaveBeenCalledWith(snapshot, "meld", {
        groups: [
          { cardIds: first.map((card) => card.id), kind: "set" },
          { cardIds: second.map((card) => card.id), kind: "set" },
        ],
      }),
    );
  },
);

it("groups completed books above open piles and lets a completed book receive more cards", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.sides[0].opened = true;
  const ace = snapshot.hand[1];
  snapshot.sides[0].melds = [
    {
      id: "open",
      creator: "you",
      kind: "set",
      rank: "Q",
      complete: false,
      dirty: false,
      bonus: 0,
      cards: Array.from({ length: 3 }, (_, index) => ({
        ...ace,
        id: `queen-${index}`,
        rank: "Q",
        value: 10,
      })),
    },
    {
      id: "closed",
      creator: "you",
      kind: "set",
      rank: "A",
      complete: true,
      dirty: false,
      bonus: 500,
      cards: Array.from({ length: 7 }, (_, index) => ({
        ...ace,
        id: `book-ace-${index}`,
      })),
    },
  ];
  snapshot.players[0].redThrees = [
    { ...ace, id: "red", rank: "3", value: -300, redThree: true },
  ];
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  const closed = await screen.findByRole("group", { name: "Completed books" });
  const open = screen.getByRole("group", { name: "Open piles" });
  expect(
    within(closed).queryByRole("group", { name: "Red threes" }),
  ).toBeNull();
  expect(within(open).getByRole("group", { name: "Red threes" })).toBeTruthy();
  expect(
    closed.compareDocumentPosition(open) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(screen.queryByText(/laid down/)).toBeNull();
  fireEvent.click(
    within(screen.getByRole("region", { name: "Your private hand" })).getByRole(
      "button",
      { name: "A of clubs" },
    ),
  );
  fireEvent.click(
    within(closed).getByRole("button", { name: "Add selected cards to A’s" }),
  );
  vi.mocked(command).mockResolvedValue(snapshot);
  fireEvent.click(screen.getByRole("button", { name: "Play draft" }));
  await waitFor(() =>
    expect(command).toHaveBeenCalledWith(snapshot, "meld", {
      groups: [{ meldId: "closed", cardIds: ["ace-clubs"] }],
    }),
  );
});
it.each([false, true])(
  "only outlines a completed book for a wild when it is already dirty (dirty: %s)",
  async (dirty) => {
    const snapshot = fixture();
    snapshot.phase = "play";
    snapshot.sides[0].opened = true;
    const ace = snapshot.hand[0];
    snapshot.hand.push({
      ...ace,
      id: "hand-joker",
      rank: "Joker",
      suit: "joker",
      value: 50,
      wild: true,
    });
    snapshot.sides[0].melds = [
      {
        id: "closed",
        creator: "you",
        kind: "set",
        rank: "A",
        complete: true,
        dirty,
        bonus: dirty ? 300 : 500,
        cards: Array.from({ length: 7 }, (_, i) => ({
          ...ace,
          id: `book-${i}`,
          rank: dirty && i >= 5 ? "2" : "A",
          wild: dirty && i >= 5,
        })),
      },
    ];
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    openRoom();
    fireEvent.click(
      await screen.findByRole("button", { name: "Joker, 50 points" }),
    );
    expect(
      Boolean(document.querySelector('[data-meld-id="closed"].legal-target')),
    ).toBe(dirty);
    expect(
      screen.queryByRole("button", { name: "Add selected cards to A’s" }) !==
        null,
    ).toBe(dirty);
  },
);

it("does not allow a later staged wild after an earlier addition would close a clean book", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.sides[0].opened = true;
  const ace = snapshot.hand[0];
  snapshot.hand.push({
    ...ace,
    id: "hand-joker",
    rank: "Joker",
    suit: "joker",
    value: 50,
    wild: true,
  });
  snapshot.sides[0].melds = [
    {
      id: "six",
      creator: "you",
      kind: "set",
      rank: "A",
      complete: false,
      dirty: false,
      bonus: 0,
      cards: Array.from({ length: 6 }, (_, i) => ({
        ...ace,
        id: `table-${i}`,
      })),
    },
  ];
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  fireEvent.click(await screen.findByRole("button", { name: "A of clubs" }));
  fireEvent.click(
    screen.getByRole("button", { name: "Add selected cards to A’s" }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Joker, 50 points" }));
  expect(
    document.querySelector('[data-meld-id="six"].legal-target'),
  ).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Add selected cards to A’s" }),
  ).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Clear draft" }));
  fireEvent.click(screen.getByRole("button", { name: "Joker, 50 points" }));
  expect(
    document.querySelector('[data-meld-id="six"].legal-target'),
  ).toBeTruthy();
  expect(command).not.toHaveBeenCalled();
});

beforeEach(() => {
  cardSettings.cardBack = "single-leaves";
  cardSettings.displayMode = "uniform";
  sound.play.mockClear();
  vi.mocked(party.confetti).mockClear();
  vi.mocked(getRoom).mockResolvedValue(fixture());
  vi.mocked(command).mockReset();
});
afterEach(() => vi.useRealTimers());

it.each([
  { before: 2, seat: 1 },
  { before: 0, seat: 0 },
])(
  "celebrates a live board's red threes growing from $before to three (seat $seat)",
  async ({ before, seat }) => {
    vi.useFakeTimers();
    const snapshot = fixture();
    snapshot.phase = "play";
    snapshot.actorId = snapshot.players[seat].id;
    const reds = Array.from({ length: 3 }, (_, index) => ({
      id: `celebration-red-${index}`,
      rank: "3",
      suit: "hearts",
      value: -300,
      wild: false,
      redThree: true,
    }));
    snapshot.players[seat].redThrees = reds.slice(0, before);
    if (seat === 0) snapshot.hand.push(...reds.slice(before));
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    await act(async () => openRoom());
    expect(party.confetti).not.toHaveBeenCalled();
    vi.mocked(getRoom).mockResolvedValue({
      ...snapshot,
      revision: 2,
      hand: seat
        ? snapshot.hand
        : snapshot.hand.filter((card) => !card.redThree),
      players: snapshot.players.map((player, index) =>
        index === seat ? { ...player, redThrees: reds } : player,
      ),
    });
    await act(async () => vi.advanceTimersByTime(3000));
    await act(async () => vi.advanceTimersByTime(20));
    const board = screen.getByRole("region", {
      name: seat ? "Poppy’s board" : "Your board",
    });
    expect(
      within(
        within(board).getByRole("group", { name: "Completed books" }),
      ).getByRole("group", { name: "Red threes" }),
    ).toBeTruthy();
    expect(sound.play.mock.calls.map(([cue]) => cue)).toEqual(
      seat ? ["select", "redThreeCelebration"] : ["redThreeCelebration"],
    );
    expect(party.confetti).toHaveBeenCalledExactlyOnceWith(
      board.querySelector(".tableau-heading"),
      { count: 90 },
    );
    await act(async () => vi.advanceTimersByTime(3000));
    expect(sound.play).toHaveBeenCalledTimes(seat ? 2 : 1);
    expect(party.confetti).toHaveBeenCalledTimes(1);
  },
);

it.each(["choose", "draw", "play"] as const)(
  "never plays an inactivity sound or shakes the phase hint in a bot game's %s phase",
  async (phase) => {
    vi.useFakeTimers();
    const snapshot = fixture();
    snapshot.phase = phase;
    snapshot.players[0].chosen = phase !== "choose";
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    await act(async () => openRoom());
    await act(async () => vi.advanceTimersByTime(60_000));
    expect(sound.play).not.toHaveBeenCalledWith("notification");
    expect(document.querySelector(".turn-message.inactivity-shake")).toBeNull();
  },
);

it.each(["choose", "draw", "play"] as const)(
  "plays a notification with the phase hint shake in an online game's %s phase",
  async (phase) => {
    vi.useFakeTimers();
    const snapshot = fixture();
    snapshot.playMode = "online";
    snapshot.phase = phase;
    snapshot.players[0].chosen = phase !== "choose";
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    await act(async () => openRoom());
    await act(async () => vi.advanceTimersByTime(14_999));
    expect(sound.play).not.toHaveBeenCalledWith("notification");
    expect(document.querySelector(".turn-message.inactivity-shake")).toBeNull();
    await act(async () => vi.advanceTimersByTime(1));
    expect(sound.play).toHaveBeenCalledExactlyOnceWith("notification");
    expect(
      document.querySelector(".turn-message.inactivity-shake"),
    ).not.toBeNull();
    await act(async () => vi.advanceTimersByTime(2000));
    expect(document.querySelector(".turn-message.inactivity-shake")).toBeNull();
    await act(async () => vi.advanceTimersByTime(60_000));
    expect(sound.play).toHaveBeenCalledExactlyOnceWith("notification");
  },
);

it("plays the online turn indicator once per turn, including when intervening turns arrive in one update", async () => {
  vi.useFakeTimers();
  let snapshot: Snapshot = {
    ...fixture(),
    playMode: "online",
    turnId: "first-turn",
  };
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  await act(async () => openRoom(true));
  const play = vi.mocked(HTMLMediaElement.prototype.play);
  expect(play).toHaveBeenCalledTimes(1);

  async function refresh(update: Partial<Snapshot>) {
    snapshot = { ...snapshot, ...update, revision: snapshot.revision + 1 };
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    await act(async () => vi.advanceTimersByTime(3000));
  }

  await refresh({ token: "drawn", phase: "play" });
  await refresh({ token: "melded" });
  await refresh({ token: "red-three-replaced" });
  expect(play).toHaveBeenCalledTimes(1);

  await refresh({
    token: "opponent-turn",
    turnId: "second-turn",
    actorId: "bot",
    phase: "draw",
  });
  expect(play).toHaveBeenCalledTimes(1);
  await refresh({
    token: "your-next-turn",
    turnId: "third-turn",
    actorId: "you",
  });
  expect(play).toHaveBeenCalledTimes(2);
  await refresh({ token: "drawn-again", phase: "play" });
  expect(play).toHaveBeenCalledTimes(2);

  // A poll may skip a whole opponent turn while the browser is in the background.
  await refresh({
    token: "returned-between-polls",
    turnId: "fifth-turn",
    phase: "draw",
  });
  expect(play).toHaveBeenCalledTimes(3);
  await refresh({ token: "discard-picked-up", pickupDrawPending: true });
  await refresh({
    token: "followup-drawn",
    pickupDrawPending: false,
    phase: "play",
  });
  expect(play).toHaveBeenCalledTimes(3);
});

it("announces choosing a hand separately from the first playable turn", async () => {
  vi.useFakeTimers();
  const snapshot: Snapshot = {
    ...fixture(),
    playMode: "online",
    phase: "choose",
    turnId: "first-turn",
  };
  snapshot.players[0].chosen = false;
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  await act(async () => openRoom(true));
  const play = vi.mocked(HTMLMediaElement.prototype.play);
  expect(play).toHaveBeenCalledTimes(1);

  vi.mocked(getRoom).mockResolvedValue({
    ...snapshot,
    revision: 2,
    token: "chosen",
    phase: "draw",
    players: snapshot.players.map((player) => ({ ...player, chosen: true })),
  });
  await act(async () => vi.advanceTimersByTime(3000));
  expect(play).toHaveBeenCalledTimes(2);
});

it.each([
  { mode: "uniform", bot: false, expected: "royal-fan" },
  { mode: "players", bot: false, expected: "ginkgo" },
  { mode: "uniform", bot: true, expected: "royal-fan" },
  { mode: "players", bot: true, expected: "royal-fan" },
])("uses the viewed player's design or your design for bots ($mode, bot: $bot)", async ({ mode, bot, expected }) => {
  cardSettings.cardBack = "royal-fan";
  cardSettings.displayMode = mode;
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.discardFaceDown = true;
  snapshot.discardCount = 1;
  snapshot.players[0].cardBack = "royal-fan";
  snapshot.players[1].bot = bot;
  snapshot.players[1].cardBack = bot ? "single-leaves" : "ginkgo";
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  await screen.findByRole("region", { name: "Your board" });
  const piles = screen.getByRole("group", { name: "Draw piles" });
  const designs = () => [...piles.querySelectorAll<HTMLElement>(".card[data-card-back]")].map(card => card.dataset.cardBack);
  expect(designs()).toEqual(["royal-fan", "royal-fan"]);
  piles.querySelectorAll("img").forEach(image => fireEvent.load(image));
  fireEvent.click(screen.getByRole("button", { name: "Next board" }));
  expect(designs()).toEqual(Array(2).fill(expected));
  expect(piles.querySelectorAll('[data-back-layer="previous"]')).toHaveLength(expected === "ginkgo" ? 2 : 0);
  const hand = screen.getByRole("region", { name: "Poppy’s hand" });
  expect([...hand.querySelectorAll<HTMLElement>(".public-hand-cards [data-card-back]")].map(card => card.dataset.cardBack)).toEqual(Array(11).fill(expected));
  const foot = within(hand).getByRole("group", { name: "Poppy’s foot, 11 cards" });
  expect([...foot.querySelectorAll<HTMLElement>("[data-card-back]")].map(card => card.dataset.cardBack)).toEqual(Array(3).fill(expected));
  fireEvent.click(screen.getByRole("button", { name: "Previous board" }));
  expect(designs()).toEqual(["royal-fan", "royal-fan"]);
});

it.each([false, true])("uses the selected partner's design or your design for a bot partner (bot: %s)", async bot => {
  cardSettings.cardBack = "royal-fan";
  cardSettings.displayMode = "players";
  const snapshot = partnershipFixture();
  snapshot.players[0].cardBack = "royal-fan";
  const partner = snapshot.players.find(player => player.id === "alex")!;
  partner.bot = bot;
  partner.cardBack = "fern-sprig";
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  await screen.findByRole("region", { name: "Your board" });
  const hands = screen.getAllByRole("group", { name: "Player hands" });
  fireEvent.click(within(hands[0]).getByRole("button", { name: /^View Alex/ }));
  expect(screen.getByRole("group", { name: "Draw piles" }).querySelector("[data-card-back]")?.getAttribute("data-card-back")).toBe(bot ? "royal-fan" : "fern-sprig");
});

it("browses individual boards with their concealed hands and a real follow checkbox", async () => {
  openRoom();
  const ownBoard = await screen.findByRole("region", { name: "Your board" });
  expect(within(ownBoard).getByRole("heading", { name: "You" })).toBeTruthy();
  const follow = screen.getByRole("checkbox", {
    name: "Follow turn",
  }) as HTMLInputElement;
  expect(follow.checked).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Next board" }));
  expect(screen.getByRole("region", { name: "Poppy’s board" })).toBeTruthy();
  expect(follow.checked).toBe(true);
  expect(
    screen
      .getByRole("region", { name: "Poppy’s hand" })
      .querySelectorAll(".public-hand-cards .card"),
  ).toHaveLength(11);
  fireEvent.keyDown(screen.getByRole("region", { name: "Poppy’s board" }), {
    key: "ArrowLeft",
  });
  expect(screen.getByRole("region", { name: "Your board" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Next board" }));
  fireEvent.click(follow);
  expect(follow.checked).toBe(false);
  fireEvent.click(follow);
  expect(follow.checked).toBe(true);
  expect(screen.getByRole("region", { name: "Your board" })).toBeTruthy();
});

it("lists individual players in board order and keeps viewed, turn, and dealer markers independent", async () => {
  vi.useFakeTimers();
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.players.reverse();
  snapshot.sides[0].score = 1250;
  snapshot.sides[1].score = 750;
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  await act(async () => openRoom());
  const nav = within(screen.getByRole("navigation", { name: "Player boards" }));
  const buttons = nav.getAllByRole("button");
  expect(buttons.map((button) => button.getAttribute("aria-label"))).toEqual([
    "View your board, 1,250 points, current turn",
    "View Poppy’s board, 750 points, dealer",
  ]);
  const you = buttons[0];
  const poppy = buttons[1];
  expect(you.getAttribute("aria-current")).toBe("step");
  expect(within(poppy).getByRole("img", { name: "Dealer" })).toBeTruthy();
  const hand = within(
    screen.getByRole("region", { name: "Your private hand" }),
  );
  fireEvent.click(hand.getByRole("button", { name: "A of clubs" }));
  fireEvent.click(poppy);
  expect(screen.getByRole("region", { name: "Poppy’s board" })).toBeTruthy();
  expect(poppy.getAttribute("aria-pressed")).toBe("true");
  expect(you.getAttribute("aria-current")).toBe("step");
  expect(screen.getByRole("region", { name: "Poppy’s hand" })).toBeTruthy();
  fireEvent.click(you);
  expect(
    within(screen.getByRole("region", { name: "Your private hand" }))
      .getByRole("button", { name: "A of clubs" })
      .getAttribute("aria-pressed"),
  ).toBe("true");
  fireEvent.click(poppy);
  expect(
    (screen.getByRole("checkbox", { name: "Follow turn" }) as HTMLInputElement)
      .checked,
  ).toBe(true);
  const next = { ...snapshot, revision: 2, token: "turn-2", actorId: "bot" };
  vi.mocked(getRoom).mockResolvedValue(next);
  await act(async () => vi.advanceTimersByTime(3000));
  expect(poppy.getAttribute("aria-current")).toBe("step");
  expect(you.hasAttribute("aria-current")).toBe(false);
  fireEvent.click(you);
  expect(screen.getByRole("region", { name: "Your board" })).toBeTruthy();
  expect(poppy.getAttribute("aria-current")).toBe("step");
  vi.mocked(getRoom).mockResolvedValue({
    ...next,
    revision: 3,
    token: "round-2",
    round: 2,
    dealerId: "you",
  });
  await act(async () => vi.advanceTimersByTime(3000));
  expect(within(you).getByRole("img", { name: "Dealer" })).toBeTruthy();
  expect(within(poppy).queryByRole("img", { name: "Dealer" })).toBeNull();
  expect(command).not.toHaveBeenCalled();
});

it("silently changes turns, including when play returns to you", async () => {
  vi.useFakeTimers();
  const snapshot = fixture();
  snapshot.actorId = "bot";
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  await act(async () => openRoom());
  sound.play.mockClear();
  vi.mocked(getRoom).mockResolvedValue({
    ...snapshot,
    revision: 2,
    token: "your-next-turn",
    actorId: "you",
  });
  await act(async () => vi.advanceTimersByTime(3000));
  expect(
    screen.getByRole<HTMLButtonElement>("button", {
      name: "Draw 2 cards from the stack",
    }).disabled,
  ).toBe(false);
  expect(sound.play).not.toHaveBeenCalled();
  vi.mocked(getRoom).mockResolvedValue({
    ...snapshot,
    revision: 3,
    token: "poppys-next-turn",
  });
  await act(async () => vi.advanceTimersByTime(3000));
  expect(sound.play).not.toHaveBeenCalled();
});

it.each(["desktop", "mobile", "reduced"])(
  "sounds bot draws, melds, and discards once each on %s",
  async (layout) => {
    vi.useFakeTimers();
    vi.mocked(window.matchMedia).mockImplementation(
      (query) =>
        ({
          matches:
            (layout !== "mobile" && query === "(min-width: 769px)") ||
            (layout === "mobile" && query === "(max-width: 768px)") ||
            (layout === "reduced" &&
              query === "(prefers-reduced-motion: reduce)"),
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
        }) as unknown as MediaQueryList,
    );
    const source = fixture();
    source.actorId = "bot";
    source.tableEvents = [];
    vi.mocked(getRoom).mockResolvedValue(source);
    await act(async () => openRoom());
    expect(sound.play).not.toHaveBeenCalled();

    const drawn: Snapshot = {
      ...source,
      revision: 2,
      phase: "play",
      stockCount: source.stockCount - 2,
      players: source.players.map((player) =>
        player.bot ? { ...player, handCount: player.handCount + 2 } : player,
      ),
      tableEvents: [
        {
          id: "bot-draw",
          playerId: "bot",
          kind: "draw",
          count: 2,
          card: null,
          faceDown: false,
        },
      ],
    };
    vi.mocked(getRoom).mockResolvedValue(drawn);
    await act(async () => vi.advanceTimersByTime(3000));
    expect(sound.play).toHaveBeenCalledExactlyOnceWith("select");

    const melded = structuredClone(drawn);
    melded.revision = 3;
    melded.sides[1].melds.push({
      id: "bot-aces",
      creator: "bot",
      kind: "set",
      rank: "A",
      cards: source.hand.map((card) => ({ ...card, id: `bot-${card.id}` })),
      complete: false,
      dirty: false,
      bonus: 0,
    });
    vi.mocked(getRoom).mockResolvedValue(melded);
    await act(async () => vi.advanceTimersByTime(3000));
    expect(sound.play).toHaveBeenCalledTimes(2);

    const discarded: Snapshot = {
      ...melded,
      revision: 4,
      actorId: "you",
      phase: "draw",
      token: "your-next-turn",
      discard: { ...source.hand[0], id: "bot-discard" },
      discardCount: 1,
      tableEvents: [
        ...drawn.tableEvents!,
        {
          id: "bot-discard",
          playerId: "bot",
          kind: "discard",
          count: 1,
          card: { ...source.hand[0], id: "bot-discard" },
          faceDown: false,
        },
      ],
    };
    vi.mocked(getRoom).mockResolvedValue(discarded);
    await act(async () => vi.advanceTimersByTime(3000));
    expect(sound.play.mock.calls.map(([cue]) => cue)).toEqual([
      "select",
      "select",
      "select",
    ]);
    await act(async () => vi.advanceTimersByTime(3000));
    expect(sound.play).toHaveBeenCalledTimes(3);
  },
);

it("disables other player tokens before choosing a hand and keeps your private choice visible", async () => {
  const snapshot = fixture();
  snapshot.phase = "choose";
  snapshot.players[0].chosen = false;
  snapshot.footPreview = [
    [snapshot.hand[0], snapshot.hand[1]],
    [snapshot.hand[1], snapshot.hand[2]],
  ];
  snapshot.hand = [];
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  const nav = within(
    await screen.findByRole("navigation", { name: "Player boards" }),
  );
  expect(screen.getByRole("button", { name: /Play pile 1/ })).toBeTruthy();
  expect(
    nav
      .getAllByRole("button")
      .every((button) => !button.hasAttribute("aria-current")),
  ).toBe(true);
  const other = nav.getByRole<HTMLButtonElement>("button", {
    name: /^View Poppy’s board/,
  });
  expect(other.disabled).toBe(true);
  fireEvent.click(other);
  expect(screen.getByRole("region", { name: "Your board" })).toBeTruthy();
  expect(screen.getByRole("button", { name: /Play pile 1/ })).toBeTruthy();
  fireEvent.click(nav.getByRole("button", { name: /^View your board/ }));
  expect(screen.getByRole("button", { name: /Play pile 1/ })).toBeTruthy();
  expect(command).not.toHaveBeenCalled();
});

it("keeps scores in the dismissible menu and can open and close the score sheet", async () => {
  openRoom();
  await screen.findByRole("region", { name: "Your board" });
  const summary = screen.getByLabelText("Game information and scores");
  const menu = summary.closest("details")!;
  expect(menu.open).toBe(false);
  fireEvent.click(summary);
  expect(menu.open).toBe(true);
  expect(
    within(menu).getByRole("heading", { name: "Your progress" }),
  ).toBeTruthy();
  expect(within(menu).queryByText("Players / decks")).toBeNull();
  expect(within(menu).queryByText("Connection")).toBeNull();
  expect(within(menu).queryByText("Table", { exact: true })).toBeNull();
  expect(within(menu).queryByText("Game", { exact: true })).toBeNull();
  expect(within(menu).queryByRole("link", { name: "Rules" })).toBeNull();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(menu.open).toBe(false);
  expect(document.activeElement).toBe(summary);
  fireEvent.click(summary);
  fireEvent.pointerDown(screen.getByRole("region", { name: "Your board" }));
  expect(menu.open).toBe(false);
  fireEvent.click(summary);
  fireEvent.click(
    within(menu).getByRole("button", { name: "View score sheet" }),
  );
  expect(menu.open).toBe(false);
  expect(screen.getByRole("dialog", { name: "Score sheet" })).toBeTruthy();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("dialog", { name: "Score sheet" })).toBeNull();
  fireEvent.click(summary);
  fireEvent.click(within(menu).getByRole("button", { name: "Concede" }));
  expect(menu.open).toBe(false);
  const dialog = screen.getByRole("dialog", { name: "Concede" });
  expect(
    within(dialog).getByText("Are you sure you want to concede?"),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Stay" }));
  expect(screen.queryByRole("dialog", { name: "Concede" })).toBeNull();
});

it("offers Concede during multiplayer play and keeps the saved seat until confirmed", async () => {
  const source = { ...fixture(), playMode: "online" as const };
  vi.mocked(getRoom).mockResolvedValue(source);
  vi.mocked(command).mockResolvedValue(source);
  render(
    <MemoryRouter initialEntries={["/room/REVIEW"]}>
      <Routes>
        <Route path="/room/:code" element={<Room />} />
        <Route path="/play" element={<p>Play destination</p>} />
      </Routes>
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByLabelText("Game information and scores"));
  expect(screen.queryByRole("button", { name: "Leave table" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Leave lobby" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Concede" }));
  const dialog = screen.getByRole("dialog", { name: "Concede" });
  expect(dialog.textContent).toContain(
    "To come back later, just leave this page.",
  );
  expect(command).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole("button", { name: "Concede" }));
  await screen.findByText("Play destination");
  expect(command).toHaveBeenCalledWith(source, "concede", {});
});

it("shows a closed multiplayer lobby instead of further play controls", async () => {
  vi.mocked(getRoom).mockResolvedValue({
    ...fixture(),
    playMode: "online",
    status: "closed",
    closedReason: "one_player",
  });
  openRoom();
  await screen.findByRole("heading", { name: "LOBBY CLOSED" });
  expect(screen.getByRole("status").textContent).toContain(
    "only one player remained",
  );
  expect(screen.queryByRole("button", { name: "Draw" })).toBeNull();
  expect(command).not.toHaveBeenCalled();
});

it.each([0, 2])(
  "lets multiplayer seat %s ready up before the score reveal timer runs",
  async (seat) => {
    vi.useFakeTimers();
    const source = {
      ...endingSnapshot(
        ENDING_EXAMPLES.find((example) => example.id === "round-partners")!,
      ),
      code: "REVIEW",
    };
    source.viewerId = source.players[seat].id;
    vi.mocked(getRoom).mockResolvedValue(source);
    vi.mocked(command).mockResolvedValue({
      ...source,
      revision: source.revision + 1,
      players: source.players.map((player) =>
        player.id === source.viewerId ? { ...player, ready: true } : player,
      ),
    });
    await act(async () => openRoom());
    const next = screen.getByRole("button", { name: "Next Round" });
    expect(next.hasAttribute("disabled")).toBe(false);
    await act(async () => fireEvent.click(next));
    expect(command).toHaveBeenCalledExactlyOnceWith(source, "next_round", {});
    expect(
      screen
        .getByRole("button", { name: "Waiting for players..." })
        .hasAttribute("disabled"),
    ).toBe(true);
  },
);

it("keeps a live round's waiting button visible when hiding and restoring results", async () => {
  const source = {
    ...endingSnapshot(
      ENDING_EXAMPLES.find((example) => example.id === "round-partners")!,
    ),
    code: "REVIEW",
  };
  vi.mocked(getRoom).mockResolvedValue(source);
  const ready = {
    ...source,
    revision: source.revision + 1,
    players: source.players.map((player) =>
      player.id === source.viewerId ? { ...player, ready: true } : player,
    ),
  };
  vi.mocked(command).mockResolvedValue(ready);
  openRoom();
  const next = await screen.findByRole("button", { name: "Next Round" });
  await waitFor(() => expect(next.hasAttribute("disabled")).toBe(false));
  fireEvent.click(next);
  await screen.findByRole("button", { name: "Waiting for players..." });
  expect(command).toHaveBeenCalledWith(source, "next_round", {});
  expect(document.querySelector(".score-sheet-leaving")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Hide results" }));
  expect(screen.queryByRole("dialog", { name: "Score sheet" })).toBeNull();
  expect(document.querySelector(".turn-message")?.textContent).toBe(
    "End of round board state",
  );
  fireEvent.click(screen.getByRole("button", { name: "Show results" }));
  expect(
    screen.getByRole("button", { name: "Waiting for players..." }),
  ).toBeTruthy();
  expect(command).toHaveBeenCalledTimes(1);
});

it.each(["game-win", "game-loss", "game-partners"])(
  "plays the ending sound once for %s and leaves for the correct destination",
  async (id) => {
    vi.useFakeTimers();
    const result = {
      ...endingSnapshot(ENDING_EXAMPLES.find((example) => example.id === id)!),
      code: "REVIEW",
    };
    vi.mocked(getRoom).mockResolvedValue(result);
    await act(async () => {
      render(
        <MemoryRouter initialEntries={["/room/REVIEW"]}>
          <Routes>
            <Route path="/room/:code" element={<Room />} />
            <Route path="/" element={<p>Home destination</p>} />
            <Route path="/play" element={<p>Play destination</p>} />
          </Routes>
        </MemoryRouter>,
      );
    });
    const endingCues = () =>
      sound.play.mock.calls.filter(([cue]) => cue === "win");
    expect(screen.getByRole("heading", { name: "FINAL SCORES" })).toBeTruthy();
    expect(endingCues()).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Hide results" }));
    expect(document.querySelector(".turn-message")?.textContent).toBe(
      "End of round board state",
    );
    fireEvent.click(screen.getByRole("button", { name: "Show results" }));
    vi.mocked(getRoom).mockResolvedValue({ ...result, revision: 2 });
    await act(async () => vi.advanceTimersByTime(3000));
    expect(endingCues()).toHaveLength(1);

    const nextGame = { ...fixture(), revision: 3 };
    vi.mocked(getRoom).mockResolvedValue(nextGame);
    vi.mocked(command).mockResolvedValue(nextGame);
    fireEvent.click(screen.getByRole("button", { name: "Play Again" }));
    await act(async () => vi.advanceTimersByTime(240));
    expect(endingCues()).toHaveLength(1);
    const nextResult = { ...result, revision: 4 };
    vi.mocked(getRoom).mockResolvedValue(nextResult);
    await act(async () => vi.advanceTimersByTime(3000));
    expect(screen.getByRole("heading", { name: "FINAL SCORES" })).toBeTruthy();
    expect(endingCues()).toHaveLength(2);

    vi.mocked(command).mockResolvedValue(nextResult);
    await act(async () =>
      fireEvent.click(
        screen.getByRole("button", {
          name: result.playMode === "practice" ? "Home" : "Leave Lobby",
        }),
      ),
    );
    expect(command).toHaveBeenLastCalledWith(nextResult, "leave", {});
    expect(
      screen.getByText(
        result.playMode === "practice"
          ? "Home destination"
          : "Play destination",
      ),
    ).toBeTruthy();
  },
);

it("removes the separate foot indicator once those cards become the active hand", async () => {
  const snapshot = fixture();
  snapshot.players[0].inFoot = true;
  snapshot.players[0].footCount = 0;
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  const hand = await screen.findByRole("region", { name: "Your private hand" });
  expect(within(hand).getByText("YOUR FOOT")).toBeTruthy();
  expect(
    within(hand).queryByRole("img", { name: "Face-down card" }),
  ).toBeNull();
  expect(within(hand).queryByText(/Foot ·/)).toBeNull();
  expect(within(hand).queryByRole("group", { name: /Your foot/ })).toBeNull();
});

it("draws from the header and submits the selected opening cards", async () => {
  const snapshot = fixture();
  const drawn = {
    ...snapshot,
    phase: "play" as const,
    revision: 2,
    token: "turn-2",
  };
  vi.mocked(command)
    .mockResolvedValueOnce(drawn)
    .mockResolvedValueOnce({ ...drawn, revision: 3 });
  openRoom();
  fireEvent.click(
    await screen.findByRole("button", { name: "Draw 2 cards from the stack" }),
  );
  await waitFor(() =>
    expect(vi.mocked(command)).toHaveBeenCalledWith(snapshot, "draw", {}),
  );
  await screen.findByText(
    "Your turn. Build your melds, then discard to finish.",
  );
  for (const card of within(
    screen.getByRole("region", { name: "Your private hand" }),
  ).getAllByRole("button", { name: /^A of/ })) {
    fireEvent.click(card);
  }
  fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
  fireEvent.click(screen.getByRole("button", { name: "Play draft" }));
  await waitFor(() =>
    expect(vi.mocked(command)).toHaveBeenLastCalledWith(drawn, "meld", {
      groups: [
        { cardIds: ["ace-clubs", "ace-hearts", "ace-spades"], kind: "set" },
      ],
    }),
  );
});

it.each([2, 3])(
  "flies %s actual drawn cards into the hand once and keeps controls locked until they land",
  async (count) => {
    vi.useFakeTimers();
    const snapshot = fixture();
    snapshot.drawCount = count;
    snapshot.discard = { ...snapshot.hand[0], id: "top-discard", rank: "9" };
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    const added = Array.from({ length: count }, (_, i) => ({
      ...snapshot.hand[0],
      id: `drawn-${i}`,
      rank: String(9 + i),
    }));
    const drawn: Snapshot = {
      ...snapshot,
      phase: "play",
      revision: 2,
      token: "draw-complete",
      hand: [...snapshot.hand, ...added],
      stockCount: snapshot.stockCount - count,
    };
    vi.mocked(command).mockResolvedValue(drawn);
    await act(async () => openRoom());
    const deck = screen.getByRole<HTMLButtonElement>("button", {
      name: `Draw ${count} cards from the stack`,
    });
    expect(
      document.querySelectorAll(
        '.draw-available-indicator[data-active="true"]',
      ),
    ).toHaveLength(2);
    await act(async () => {
      fireEvent.click(deck);
      fireEvent.click(deck);
    });
    expect(command).toHaveBeenCalledExactlyOnceWith(snapshot, "draw", {});
    expect(document.querySelectorAll(".draw-card-flight")).toHaveLength(count);
    expect(
      document.querySelectorAll('.hand-card[data-draw-hidden="true"]'),
    ).toHaveLength(count);
    expect(screen.getByText(`Drawing ${count} cards…`)).toBeTruthy();
    expect(deck.disabled).toBe(true);
    expect(
      document.querySelectorAll(
        '.draw-available-indicator[data-active="true"]',
      ),
    ).toHaveLength(0);
    fireEvent.click(
      screen.getByRole("button", {
        name: "View Poppy’s board, 0 points, dealer",
      }),
    );
    expect(document.querySelectorAll(".draw-card-flight")).toHaveLength(count);
    await act(async () =>
      vi.advanceTimersByTime(
        DRAW_FLIGHT_MS + (count - 1) * DRAW_STAGGER_MS - 1,
      ),
    );
    expect(document.querySelectorAll(".draw-card-flight")).toHaveLength(count);
    await act(async () => vi.advanceTimersByTime(1));
    expect(document.querySelector(".draw-flight-layer")).toBeNull();
    expect(
      document.querySelectorAll('.hand-card[data-draw-hidden="true"]'),
    ).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: /^View your board,/ }));
    const hand = within(
      screen.getByRole("region", { name: "Your private hand" }),
    );
    expect(document.querySelectorAll(".hand-card")).toHaveLength(3 + count);
    expect(
      hand.getByRole<HTMLButtonElement>("button", { name: "9 of clubs" })
        .disabled,
    ).toBe(false);
    vi.mocked(getRoom).mockResolvedValue(drawn);
    await act(async () => vi.advanceTimersByTime(3000));
    expect(document.querySelector(".draw-flight-layer")).toBeNull();
    expect(sound.play).toHaveBeenCalledExactlyOnceWith("select");
  },
);

it("animates all three opening melds when the hand strip adjusts its scroll", async () => {
  vi.useFakeTimers();
  const before = fixture();
  before.phase = "play";
  before.sides[0].opening = 120;
  const groups = ["A", "K", "Q"].map((rank) =>
    ["clubs", "hearts", "spades"].map((suit) => ({
      ...before.hand[0],
      id: `${rank}-${suit}`,
      rank,
      suit,
      value: rank === "A" ? 20 : 10,
    })),
  );
  const spare = Array.from({ length: 12 }, (_, index) => ({
    ...before.hand[0],
    id: `spare-${index}`,
    rank: "4",
    value: 5,
  }));
  before.hand = [...groups.flat(), ...spare];
  const after: Snapshot = {
    ...before,
    revision: 2,
    token: "three-opening-melds",
    hand: spare,
    sides: before.sides.map((side) =>
      side.id
        ? side
        : {
            ...side,
            opened: true,
            melds: groups.map((cards, index) => ({
              id: `opening-${index}`,
              creator: "you",
              rank: cards[0].rank,
              kind: "set",
              complete: false,
              dirty: false,
              bonus: 0,
              cards,
            })),
          },
    ),
  };
  vi.mocked(getRoom).mockResolvedValue(before);
  vi.mocked(command).mockResolvedValue(after);
  await act(async () => openRoom());
  const hand = screen.getByRole("region", { name: "Your private hand" });
  for (const cards of groups) {
    for (const card of cards)
      fireEvent.click(
        within(hand).getByRole("button", {
          name: `${card.rank} of ${card.suit}`,
        }),
      );
    fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
  }
  expect(hand.querySelectorAll(".staged-card")).toHaveLength(9);
  await act(async () =>
    fireEvent.click(screen.getByRole("button", { name: "Play draft" })),
  );
  expect(command).toHaveBeenCalledExactlyOnceWith(before, "meld", {
    groups: groups.map((cards) => ({
      cardIds: cards.map((card) => card.id),
      kind: "set",
    })),
  });
  expect(document.querySelectorAll(".meld-card-flight")).toHaveLength(9);
  // Removing many cards can clamp the overflowing strip's scroll position.
  fireEvent.scroll(hand.querySelector(".hand-scroll")!);
  const flights = [
    ...document.querySelectorAll<HTMLElement>(".meld-card-flight"),
  ];
  expect(flights).toHaveLength(9);
  for (const [index, cards] of groups.entries())
    expect(
      flights
        .filter((flight) => flight.dataset.meldId === `opening-${index}`)
        .map((flight) => flight.dataset.cardId),
    ).toEqual(cards.map((card) => card.id));
  expect(hand.querySelectorAll(".hand-card")).toHaveLength(before.hand.length);
  expect(hand.querySelectorAll('[data-meld-hidden="true"]')).toHaveLength(9);
  await act(async () => vi.advanceTimersByTime(MELD_FLIGHT_MS - 1));
  expect(document.querySelectorAll(".meld-card-flight")).toHaveLength(9);
  await act(async () => vi.advanceTimersByTime(1));
  expect(document.querySelector(".meld-flight-layer")).toBeNull();
  expect(hand.querySelectorAll(".hand-card")).toHaveLength(spare.length);
  expect(document.querySelector('[data-meld-hidden="true"]')).toBeNull();
});

it.each([false, true])(
  "slides an accepted live draft into the server-created meld (pickup: %s)",
  async (pickup) => {
    vi.useFakeTimers();
    const before = fixture();
    before.phase = pickup ? "draw" : "play";
    before.hand.push({ ...before.hand[0], id: "spare-king", rank: "K" });
    if (pickup)
      before.discard = { ...before.hand[0], id: "top-ace", suit: "diamonds" };
    const played = [
      ...before.hand.slice(0, 3),
      ...(pickup ? [before.discard!] : []),
    ];
    const after: Snapshot = {
      ...before,
      revision: 2,
      token: "accepted-draft",
      phase: pickup ? "draw" : "play",
      pickupDrawPending: pickup,
      drawCount: pickup ? 1 : before.drawCount,
      hand: before.hand.slice(3),
      discard: pickup ? null : before.discard,
      sides: before.sides.map((side) =>
        side.id
          ? side
          : {
              ...side,
              opened: true,
              melds: [
                {
                  id: "server-new-meld",
                  creator: "you",
                  rank: "A",
                  kind: "set",
                  complete: false,
                  dirty: false,
                  bonus: 0,
                  cards: played,
                },
              ],
            },
      ),
    };
    vi.mocked(getRoom).mockResolvedValue(before);
    vi.mocked(command).mockResolvedValue(after);
    await act(async () => openRoom());
    if (pickup)
      fireEvent.click(
        screen.getByRole("button", {
          name: "Pick up and immediately play the top discard",
        }),
      );
    const hand = within(
      screen.getByRole("region", { name: "Your private hand" }),
    );
    for (const card of hand.getAllByRole("button", { name: /^A of/ }))
      fireEvent.click(card);
    fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
    sound.play.mockClear();
    await act(async () =>
      fireEvent.click(
        screen.getByRole("button", {
          name: "Play draft",
        }),
      ),
    );
    expect(command).toHaveBeenCalledExactlyOnceWith(
      before,
      pickup ? "pickup" : "meld",
      { groups: [{ cardIds: played.map((card) => card.id), kind: "set" }] },
    );
    expect(document.querySelectorAll(".meld-card-flight")).toHaveLength(
      played.length,
    );
    expect(
      [...document.querySelectorAll<HTMLElement>(".meld-card-flight")].every(
        (card) => card.dataset.meldId === "server-new-meld",
      ),
    ).toBe(true);
    expect(screen.getByText("Playing your draft…")).toBeTruthy();
    expect(document.querySelector(".hand-actions")).toBeNull();
    await act(async () => vi.advanceTimersByTime(MELD_FLIGHT_MS));
    expect(document.querySelector(".meld-flight-layer")).toBeNull();
    expect(document.querySelectorAll(".hand-card")).toHaveLength(1);
    expect(document.querySelector('[data-meld-hidden="true"]')).toBeNull();
    expect(sound.play).toHaveBeenCalledExactlyOnceWith("select");
  },
);

it.each([50, 90, 120])(
  "requires the %s-point opening including the discard before enabling Play draft",
  async (minimum) => {
    const before = fixture();
    before.sides[0].opening = minimum;
    const kings = Array.from({ length: minimum / 10 - 1 }, (_, index) => ({
      ...before.hand[0],
      id: `king-${String(index).padStart(2, "0")}`,
      rank: "K",
      value: 10,
    }));
    before.hand = [
      ...kings,
      { ...before.hand[0], id: "spare-four", rank: "4", value: 5 },
    ];
    before.discard = { ...kings[0], id: "top-king", suit: "diamonds" };
    vi.mocked(getRoom).mockResolvedValue(before);
    vi.mocked(command).mockResolvedValue({
      ...before,
      revision: 2,
      phase: "draw",
      pickupDrawPending: true,
      drawCount: 1,
      hand: before.hand.slice(-1),
      sides: before.sides.map((side) =>
        side.id ? side : { ...side, opened: true },
      ),
    });
    openRoom();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Pick up and immediately play the top discard",
      }),
    );
    const hand = within(
      screen.getByRole("region", { name: "Your private hand" }),
    );
    for (const card of hand
      .getAllByRole("button", { name: "K of clubs" })
      .slice(0, -1))
      fireEvent.click(card);
    fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
    expect(
      (
        screen.getByRole("button", {
          name: "Play draft",
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
    expect(
      (
        screen.getByRole("button", {
          name: "Draw 2 cards from the stack",
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Clear draft" }));
    for (const card of hand.getAllByRole("button", { name: "K of clubs" }))
      fireEvent.click(card);
    fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
    const play = screen.getByRole("button", {
      name: "Play draft",
    }) as HTMLButtonElement;
    expect(play.disabled).toBe(false);
    fireEvent.click(play);
    await waitFor(() =>
      expect(command).toHaveBeenCalledWith(before, "pickup", {
        groups: [
          {
            cardIds: [...kings.map((card) => card.id), "top-king"],
            kind: "set",
          },
        ],
      }),
    );
  },
);

it.each(
  ["desktop", "mobile"].flatMap((layout) =>
    [50, 90, 120].map((minimum) => ({ layout, minimum })),
  ),
)(
  "stages the entire opening with the discard at a $minimum-point minimum on $layout",
  async ({ layout, minimum }) => {
    vi.mocked(window.matchMedia).mockImplementation(
      (query) =>
        ({
          matches:
            (layout === "mobile" && query === "(max-width: 768px)") ||
            query === "(prefers-reduced-motion: reduce)",
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
        }) as unknown as MediaQueryList,
    );
    const snapshot = fixture();
    snapshot.sides[0].opening = minimum;
    const card = (id: string, rank: string, suit: string, value: number) => ({
      id,
      rank,
      suit,
      value,
      wild: rank === "2",
      redThree: false,
    });
    const jacks = [
      card("jack-clubs", "J", "clubs", 10),
      card("jack-hearts", "J", "hearts", 10),
    ];
    const queens = [
      card("queen-hearts", "Q", "hearts", 10),
      card("queen-spades", "Q", "spades", 10),
      card("two-diamonds", "2", "diamonds", 20),
    ];
    const aces = ["clubs", "hearts", "spades"].map((suit) =>
      card(`ace-${suit}`, "A", suit, 20),
    );
    const spare = card("spare-four", "4", "clubs", 5);
    snapshot.hand = [...jacks, ...queens, ...aces, spare];
    snapshot.discard = card("discard-jack", "J", "spades", 10);
    const groups = [
      {
        cardIds: [...jacks.map((card) => card.id), snapshot.discard.id],
        kind: "set",
      },
      { cardIds: queens.map((card) => card.id), kind: "set" },
      { cardIds: aces.map((card) => card.id), kind: "set" },
    ];
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    vi.mocked(command).mockResolvedValue({
      ...snapshot,
      revision: 2,
      token: "opening-pickup-accepted",
      pickupDrawPending: true,
      drawCount: 1,
      hand: [spare],
      discard: null,
      sides: snapshot.sides.map((side) =>
        side.id ? side : { ...side, opened: true },
      ),
    });
    openRoom();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Pick up and immediately play the top discard",
      }),
    );
    const hand = within(
      screen.getByRole("region", { name: "Your private hand" }),
    );
    const stage = screen.getByRole<HTMLButtonElement>("button", {
      name: "Stage meld",
    });
    const play = screen.getByRole<HTMLButtonElement>("button", {
      name: "Play draft",
    });
    for (const [index, cards] of [jacks, queens, aces].entries()) {
      for (const card of cards)
        fireEvent.click(
          hand.getByRole("button", { name: `${card.rank} of ${card.suit}` }),
        );
      expect(stage.disabled).toBe(false);
      expect(screen.queryByRole("group", { name: "Stage meld" })).toBeNull();
      if (layout === "mobile")
        expect(
          screen.getByRole("group", { name: "Add selected cards to a pile" }),
        ).toBeTruthy();
      fireEvent.click(stage);
      expect(play.disabled).toBe([30, 70, 130][index] < minimum);
      expect(
        screen.getByRole<HTMLButtonElement>("button", {
          name: "Draw 2 cards from the stack",
        }).disabled,
      ).toBe(true);
      expect(command).not.toHaveBeenCalled();
    }
    expect(document.querySelectorAll(".staged-card")).toHaveLength(8);
    await act(async () => fireEvent.click(play));
    expect(command).toHaveBeenCalledExactlyOnceWith(snapshot, "pickup", {
      groups,
    });
    expect(
      screen.getByRole<HTMLButtonElement>("button", {
        name: "Draw your second card from the deck",
      }).disabled,
    ).toBe(false);
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "Stage meld" })
        .disabled,
    ).toBe(true);
  },
);

it("restores the one-card deck prompt after reconnecting and locks both discard controls until it lands", async () => {
  vi.useFakeTimers();
  const before = fixture();
  before.pickupDrawPending = true;
  before.drawCount = 1;
  before.sides[0].opened = true;
  before.discard = { ...before.hand[0], id: "lower-discard", rank: "K" };
  const extra = { ...before.hand[0], id: "second-draw", rank: "Q" };
  const after: Snapshot = {
    ...before,
    revision: 2,
    token: "second-draw-done",
    phase: "play",
    pickupDrawPending: false,
    drawCount: 2,
    hand: [...before.hand, extra],
  };
  vi.mocked(getRoom).mockResolvedValue(before);
  vi.mocked(command).mockResolvedValue(after);
  await act(async () => openRoom());
  const deck = screen.getByRole("button", {
    name: "Draw your second card from the deck",
  }) as HTMLButtonElement;
  expect(deck.disabled).toBe(false);
  expect(deck.getAttribute("data-draw-available")).toBe("true");
  expect(document.querySelector(".draw-two")).toBeNull();
  expect(
    (
      screen.getByRole("button", {
        name: "Pick up and immediately play the top discard",
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  expect(
    (
      screen.getByRole("button", {
        name: "Discard",
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  expect(screen.queryByRole("tooltip")).toBeNull();
  const discardControl = screen.getByRole("group", { name: "Discard" });
  fireEvent.mouseEnter(discardControl);
  expect(screen.getByRole("tooltip").textContent).toBe(
    "Draw your second card from the deck first.",
  );
  fireEvent.mouseLeave(discardControl);
  expect(screen.queryByRole("tooltip")).toBeNull();
  fireEvent.focus(discardControl);
  expect(screen.getByRole("tooltip").textContent).toBe(
    "Draw your second card from the deck first.",
  );
  fireEvent.blur(discardControl);
  expect(screen.queryByRole("tooltip")).toBeNull();
  await act(async () => fireEvent.click(deck));
  expect(command).toHaveBeenCalledExactlyOnceWith(before, "draw", {});
  expect(document.querySelectorAll(".draw-card-flight")).toHaveLength(1);
  expect(screen.getByText("Drawing 1 card…")).toBeTruthy();
  expect(document.querySelector(".draw-two")).toBeNull();
  await act(async () => vi.advanceTimersByTime(DRAW_FLIGHT_MS));
  const hand = within(
    screen.getByRole("region", { name: "Your private hand" }),
  );
  fireEvent.click(hand.getByRole("button", { name: "Q of clubs" }));
  expect(
    (
      screen.getByRole("button", {
        name: "Discard",
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(false);
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("restores draw availability after a failed request without inventing new cards", async () => {
  vi.useFakeTimers();
  vi.mocked(command).mockRejectedValue(
    new Error("The draw could not be completed."),
  );
  await act(async () => openRoom());
  const deck = screen.getByRole<HTMLButtonElement>("button", {
    name: "Draw 2 cards from the stack",
  });
  await act(async () => fireEvent.click(deck));
  expect(screen.getByText("The draw could not be completed.")).toBeTruthy();
  expect(deck.disabled).toBe(false);
  expect(document.querySelector(".draw-flight-layer")).toBeNull();
  expect(
    document.querySelectorAll('.hand-card[data-draw-hidden="true"]'),
  ).toHaveLength(0);
  expect(document.querySelectorAll(".hand-card")).toHaveLength(3);
});

it("shows drawn cards immediately when reduced motion is preferred", async () => {
  vi.useFakeTimers();
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
  const snapshot = fixture();
  vi.mocked(command).mockResolvedValue({
    ...snapshot,
    phase: "play",
    revision: 2,
    hand: [
      ...snapshot.hand,
      { ...snapshot.hand[0], id: "drawn-card", rank: "9" },
    ],
  });
  await act(async () => openRoom());
  await act(async () =>
    fireEvent.click(
      screen.getByRole("button", { name: "Draw 2 cards from the stack" }),
    ),
  );
  expect(document.querySelector(".draw-flight-layer")).toBeNull();
  expect(
    document.querySelectorAll('.hand-card[data-draw-hidden="true"]'),
  ).toHaveLength(0);
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "9 of clubs" })
      .disabled,
  ).toBe(false);
});

it("only enables Stage meld for a valid selected group", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.hand.push({
    id: "king",
    rank: "K",
    suit: "clubs",
    value: 10,
    wild: false,
    redThree: false,
  });
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  const stage = (await screen.findByRole("button", {
    name: "Stage meld",
  })) as HTMLButtonElement;
  expect(stage.disabled).toBe(true);
  expect(screen.queryByRole("button", { name: "Stage flush" })).toBeNull();
  const hand = within(
    screen.getByRole("region", { name: "Your private hand" }),
  );
  const aces = hand.getAllByRole("button", { name: /^A of/ });
  fireEvent.click(aces[0]);
  expect(stage.disabled).toBe(true);
  fireEvent.click(aces[1]);
  expect(stage.disabled).toBe(true);
  fireEvent.click(aces[2]);
  expect(stage.disabled).toBe(false);
  fireEvent.click(hand.getByRole("button", { name: "K of clubs" }));
  expect(stage.disabled).toBe(true);
  fireEvent.click(hand.getByRole("button", { name: "K of clubs" }));
  expect(stage.disabled).toBe(false);
  fireEvent.click(stage);
  expect(stage.disabled).toBe(true);
  expect(screen.getByRole("button", { name: "Play draft" })).toBeTruthy();
});

it.each([false, true])(
  "keeps the staged draft in the hand header and clears all staged and selected cards (opened: %s)",
  async (opened) => {
    const snapshot = fixture();
    snapshot.phase = "play";
    snapshot.sides[0].opened = opened;
    snapshot.hand.push(
      ...snapshot.hand.map((card) => ({
        ...card,
        id: `king-${card.suit}`,
        rank: "K",
        value: 10,
      })),
      {
        ...snapshot.hand[0],
        id: "tail",
        rank: "4",
        value: 5,
      },
    );
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    openRoom();
    const hand = await screen.findByRole("region", {
      name: "Your private hand",
    });
    const header = hand.querySelector(".hand-heading")!;
    const status = within(header as HTMLElement).getByRole("status");
    expect(status.textContent).toBe("");

    for (const card of within(hand).getAllByRole("button", { name: /^A of/ }))
      fireEvent.click(card);
    fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
    const capsule = within(status).getByRole("group", { name: "Staged draft" });
    expect(within(capsule).getByText("1 new meld")).toBeTruthy();
    expect(capsule.querySelector("strong")?.getAttribute("aria-label")).toBe(
      opened ? "60 points" : "60 points, 50 points to open",
    );
    expect(hand.querySelectorAll(".draft-summary")).toHaveLength(1);
    expect(header.contains(capsule)).toBe(true);

    for (const card of within(hand).getAllByRole("button", { name: /^K of/ }))
      fireEvent.click(card);
    fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
    expect(within(capsule).getByText("2 new melds")).toBeTruthy();
    expect(capsule.querySelector("strong")?.getAttribute("aria-label")).toBe(
      opened ? "90 points" : "90 points, 50 points to open",
    );
    fireEvent.click(within(hand).getByRole("button", { name: "4 of clubs" }));
    fireEvent.click(
      within(capsule).getByRole("button", { name: "Clear draft" }),
    );
    expect(status.textContent).toBe("");
    expect(hand.querySelectorAll(".staged-card")).toHaveLength(0);
    expect(
      within(hand).queryByRole("button", { name: "clear selection" }),
    ).toBeNull();
    expect(
      (
        within(hand).getByRole("button", {
          name: "Play draft",
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
    expect(command).not.toHaveBeenCalled();
  },
);

it("counts added physical cards across repeated stages separately from new melds", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.sides[0].opened = true;
  snapshot.sides[0].melds = [
    {
      id: "existing-aces",
      creator: "you",
      kind: "set",
      rank: "A",
      cards: snapshot.hand.map((card) => ({ ...card, id: `table-${card.id}` })),
      complete: false,
      dirty: false,
      bonus: 0,
    },
  ];
  snapshot.hand.push(
    ...snapshot.hand.map((card) => ({
      ...card,
      id: `king-${card.suit}`,
      rank: "K",
      value: 10,
    })),
  );
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  const hand = within(
    await screen.findByRole("region", { name: "Your private hand" }),
  );
  const addAce = (suit: string) => {
    fireEvent.click(hand.getByRole("button", { name: `A of ${suit}` }));
    fireEvent.click(
      screen.getByRole("button", { name: "Add selected cards to A’s" }),
    );
  };
  addAce("clubs");
  const capsule = screen.getByRole("group", { name: "Staged draft" });
  expect(within(capsule).getByText("1 card added")).toBeTruthy();
  addAce("hearts");
  expect(within(capsule).getByText("2 cards added")).toBeTruthy();
  expect(within(capsule).getByLabelText("40 points")).toBeTruthy();

  for (const card of hand.getAllByRole("button", { name: /^K of/ }))
    fireEvent.click(card);
  fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
  expect(within(capsule).getByText("1 new meld + 2 cards added")).toBeTruthy();
  expect(within(capsule).getByLabelText("70 points")).toBeTruthy();
  addAce("spades");
  expect(within(capsule).getByText("1 new meld + 3 cards added")).toBeTruthy();
  expect(within(capsule).getByLabelText("90 points")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Play draft" }).textContent).toBe(
    "Play draft",
  );
  expect(command).not.toHaveBeenCalled();
});

it("keeps the Stage meld label when existing piles match and stages a separate meld", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.sides[0].opened = true;
  snapshot.sides[0].melds = [
    {
      id: "existing-aces",
      creator: "you",
      kind: "set",
      rank: "A",
      cards: snapshot.hand.map((card) => ({ ...card, id: `table-${card.id}` })),
      complete: false,
      dirty: false,
      bonus: 0,
    },
  ];
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  vi.mocked(command).mockResolvedValue({ ...snapshot, revision: 2 });
  openRoom();
  const hand = within(
    await screen.findByRole("region", { name: "Your private hand" }),
  );
  const aces = hand.getAllByRole("button", { name: /^A of/ });
  fireEvent.click(aces[0]);
  expect(
    (screen.getByRole("button", { name: "Stage meld" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  expect(
    screen.getByRole("button", { name: "Add selected cards to A’s" }),
  ).toBeTruthy();
  fireEvent.click(aces[1]);
  expect(
    (screen.getByRole("button", { name: "Stage meld" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  fireEvent.click(aces[2]);
  expect(
    (screen.getByRole("button", { name: "Stage meld" }) as HTMLButtonElement)
      .disabled,
  ).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "clear selection" }));
  expect(screen.getByRole("button", { name: "Stage meld" })).toBeTruthy();
  for (const ace of aces) fireEvent.click(ace);
  fireEvent.click(screen.getByRole("button", { name: "Next board" }));
  expect(
    screen.queryByRole("button", { name: /^Add selected cards to/ }),
  ).toBeNull();
  expect(screen.queryByRole("button", { name: "Stage meld" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Previous board" }));
  fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
  fireEvent.click(screen.getByRole("button", { name: "Play draft" }));
  await waitFor(() =>
    expect(command).toHaveBeenCalledWith(snapshot, "meld", {
      groups: [{ cardIds: snapshot.hand.map((card) => card.id), kind: "set" }],
    }),
  );
});

it("automatically stages a straight flush with the correct move type", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.sides[0].opened = true;
  snapshot.hand = ["5", "6", "7"].map((rank) => ({
    id: `heart-${rank}`,
    rank,
    suit: "hearts",
    value: 5,
    wild: false,
    redThree: false,
  }));
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  vi.mocked(command).mockResolvedValue({ ...snapshot, revision: 2 });
  openRoom();
  const hand = within(
    await screen.findByRole("region", { name: "Your private hand" }),
  );
  for (const rank of ["7", "5", "6"])
    fireEvent.click(hand.getByRole("button", { name: `${rank} of hearts` }));
  fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
  fireEvent.click(screen.getByRole("button", { name: "Play draft" }));
  await waitFor(() =>
    expect(command).toHaveBeenCalledWith(snapshot, "meld", {
      groups: [{ cardIds: ["heart-7", "heart-5", "heart-6"], kind: "run" }],
    }),
  );
});

it("includes the top discard when detecting a staged matching pile", async () => {
  const snapshot = fixture();
  snapshot.hand = snapshot.hand.slice(0, 2);
  snapshot.discard = {
    ...snapshot.hand[0],
    id: "discard-ace",
    suit: "diamonds",
  };
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  vi.mocked(command).mockResolvedValue({
    ...snapshot,
    revision: 2,
    phase: "play",
  });
  openRoom();
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Pick up and immediately play the top discard",
    }),
  );
  const stage = screen.getByRole("button", {
    name: "Stage meld",
  }) as HTMLButtonElement;
  expect(stage.disabled).toBe(true);
  const hand = within(
    screen.getByRole("region", { name: "Your private hand" }),
  );
  for (const ace of hand.getAllByRole("button", { name: /^A of/ }))
    fireEvent.click(ace);
  expect(stage.disabled).toBe(false);
  fireEvent.click(stage);
  fireEvent.click(screen.getByRole("button", { name: "Play draft" }));
  await waitFor(() =>
    expect(command).toHaveBeenCalledWith(snapshot, "pickup", {
      groups: [
        { cardIds: ["ace-clubs", "ace-hearts", "discard-ace"], kind: "set" },
      ],
    }),
  );
});

it.each(
  ["Joker", "2"].flatMap((wild) =>
    [false, true].map((wildFirst) => ({ wild, wildFirst })),
  ),
)(
  "stages and submits the discarded king with one king and $wild (wild first: $wildFirst)",
  async ({ wild, wildFirst }) => {
    const snapshot = fixture();
    snapshot.sides[0].opened = true;
    const king = { ...snapshot.hand[0], id: "hand-king", rank: "K", value: 10 };
    const wildCard = {
      ...king,
      id: "hand-wild",
      rank: wild,
      suit: wild === "Joker" ? "joker" : "clubs",
      value: wild === "Joker" ? 50 : 20,
      wild: true,
    };
    snapshot.hand = [king, wildCard, { ...king, id: "ten", rank: "10" }];
    snapshot.discard = { ...king, id: "discard-king", suit: "hearts" };
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    vi.mocked(command).mockResolvedValue({ ...snapshot, revision: 2 });
    openRoom();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Pick up and immediately play the top discard",
      }),
    );
    const hand = within(
      screen.getByRole("region", { name: "Your private hand" }),
    );
    const kingButton = hand.getByRole<HTMLButtonElement>("button", {
      name: "K of clubs",
    });
    const wildButton = hand.getByRole<HTMLButtonElement>("button", {
      name: wild === "Joker" ? "Joker, 50 points" : "2 of clubs",
    });
    expect(kingButton.disabled).toBe(false);
    expect(wildButton.disabled).toBe(false);
    expect(
      hand.getByRole<HTMLButtonElement>("button", { name: "10 of clubs" })
        .disabled,
    ).toBe(true);
    const stage = screen.getByRole<HTMLButtonElement>("button", {
      name: "Stage meld",
    });
    const buttons = wildFirst
      ? [wildButton, kingButton]
      : [kingButton, wildButton];
    fireEvent.click(buttons[0]);
    expect(stage.disabled).toBe(true);
    fireEvent.click(buttons[1]);
    expect(stage.disabled).toBe(false);
    fireEvent.click(stage);
    fireEvent.click(screen.getByRole("button", { name: "Play draft" }));
    await waitFor(() =>
      expect(command).toHaveBeenCalledWith(snapshot, "pickup", {
        groups: [
          {
            cardIds: [
              ...(wildFirst ? [wildCard.id, king.id] : [king.id, wildCard.id]),
              "discard-king",
            ],
            kind: "set",
          },
        ],
      }),
    );
  },
);

it.each(["2", "Joker"])(
  "stages and plays a discarded %s with two matching hand cards",
  async (rank) => {
    const snapshot = fixture();
    snapshot.hand = snapshot.hand.slice(0, 2);
    snapshot.discard = {
      ...snapshot.hand[0],
      id: "discard-wild",
      rank,
      suit: rank === "Joker" ? "joker" : "diamonds",
      wild: true,
      value: rank === "Joker" ? 50 : 20,
    };
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    vi.mocked(command).mockResolvedValue({ ...snapshot, revision: 2 });
    openRoom();
    const pickup = await screen.findByRole<HTMLButtonElement>("button", {
      name: "Pick up and immediately play the top discard",
    });
    expect(pickup.disabled).toBe(false);
    fireEvent.click(pickup);
    const hand = within(
      screen.getByRole("region", { name: "Your private hand" }),
    );
    for (const ace of hand.getAllByRole<HTMLButtonElement>("button", {
      name: /^A of/,
    })) {
      expect(ace.disabled).toBe(false);
      fireEvent.click(ace);
    }
    const stage = screen.getByRole<HTMLButtonElement>("button", {
      name: "Stage meld",
    });
    expect(stage.disabled).toBe(false);
    fireEvent.click(stage);
    fireEvent.click(screen.getByRole("button", { name: "Play draft" }));
    await waitFor(() =>
      expect(command).toHaveBeenCalledWith(snapshot, "pickup", {
        groups: [
          { cardIds: ["ace-clubs", "ace-hearts", "discard-wild"], kind: "set" },
        ],
      }),
    );
  },
);

it("cancels a staged pickup from the discard label and restores drawing without changing cards", async () => {
  const snapshot = fixture();
  snapshot.discard = {
    ...snapshot.hand[0],
    id: "discard-ace",
    suit: "diamonds",
  };
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  const pickup = await screen.findByRole("button", {
    name: "Pick up and immediately play the top discard",
  });
  const draw = screen.getByRole("button", {
    name: "Draw 2 cards from the stack",
  }) as HTMLButtonElement;
  fireEvent.click(pickup);
  expect(pickup.getAttribute("aria-pressed")).toBe("true");
  expect(draw.disabled).toBe(true);
  expect(document.querySelector(".turn-message")?.textContent).toBe(
    "Play the top discard onto your board.",
  );
  expect(document.querySelector(".pickup-notice")).toBeNull();
  const hand = within(
    screen.getByRole("region", { name: "Your private hand" }),
  );
  for (const ace of hand.getAllByRole("button", { name: /^A of/ }).slice(0, 2))
    fireEvent.click(ace);
  fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
  expect(document.querySelectorAll(".staged-card")).toHaveLength(2);
  expect(pickup.getAttribute("data-staged")).toBe("true");
  expect(
    document.getElementById(pickup.getAttribute("aria-describedby")!)
      ?.textContent,
  ).toBe("STAGED");
  const cancel = screen.getByRole("button", { name: "Cancel pickup" });
  expect(cancel.closest(".draw-pile")?.contains(pickup)).toBe(true);
  fireEvent.click(cancel);
  expect(pickup.getAttribute("aria-pressed")).toBe("false");
  expect(pickup.getAttribute("data-staged")).toBe("false");
  expect(document.querySelector(".discard-face .staged-label")).toBeNull();
  expect(draw.disabled).toBe(false);
  expect(
    document.querySelectorAll(".staged-card, .hand-card .selected"),
  ).toHaveLength(0);
  expect(document.querySelectorAll(".hand-card")).toHaveLength(
    snapshot.hand.length,
  );
  expect(document.querySelector(".discard-caption")?.textContent).toContain(
    "Discard",
  );
  expect(document.querySelector(".turn-message")?.textContent).toBe(
    "Your turn. Draw 2 cards, or play the top discard.",
  );
  expect(command).not.toHaveBeenCalled();
});

it.each(["desktop", "mobile"])(
  "locks further staging until the pickup meld is played and the second card is drawn on %s",
  async (layout) => {
    vi.mocked(window.matchMedia).mockImplementation(
      (query) =>
        ({
          matches:
            (layout === "mobile" && query === "(max-width: 768px)") ||
            query === "(prefers-reduced-motion: reduce)",
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
        }) as unknown as MediaQueryList,
    );
    const snapshot = fixture();
    snapshot.sides[0].opened = true;
    snapshot.discard = {
      ...snapshot.hand[0],
      id: "discard-ace",
      suit: "diamonds",
    };
    snapshot.hand.push(
      ...["clubs", "hearts", "spades"].map((suit) => ({
        ...snapshot.hand[0],
        id: `king-${suit}`,
        rank: "K",
        suit,
      })),
      {
        ...snapshot.hand[0],
        id: "joker",
        rank: "Joker",
        suit: "joker",
        wild: true,
      },
    );
    snapshot.sides[0].melds = ["A", "K"].map((rank) => ({
      id: `table-${rank}`,
      creator: "you",
      kind: "set",
      rank,
      complete: false,
      dirty: false,
      bonus: 0,
      cards: Array.from({ length: 3 }, (_, index) => ({
        ...snapshot.hand[0],
        id: `table-${rank}-${index}`,
        rank,
      })),
    }));
    const pickupIds = ["ace-clubs", "joker", "ace-hearts", "discard-ace"];
    const accepted: Snapshot = {
      ...snapshot,
      revision: 2,
      token: "pickup-accepted",
      pickupDrawPending: true,
      drawCount: 1,
      discard: null,
      hand: snapshot.hand.filter((card) => !pickupIds.includes(card.id)),
      sides: snapshot.sides.map((side) =>
        side.id
          ? side
          : {
              ...side,
              melds: [
                ...side.melds,
                {
                  id: "pickup-aces",
                  creator: "you",
                  kind: "set",
                  rank: "A",
                  complete: false,
                  dirty: true,
                  bonus: 0,
                  cards: [
                    ...snapshot.hand.filter((card) =>
                      pickupIds.includes(card.id),
                    ),
                    snapshot.discard!,
                  ],
                },
              ],
            },
      ),
    };
    const drawn: Snapshot = {
      ...accepted,
      revision: 3,
      token: "second-card-drawn",
      phase: "play",
      pickupDrawPending: false,
      drawCount: 2,
      hand: [
        ...accepted.hand,
        { ...snapshot.hand[0], id: "second-card", rank: "Q" },
      ],
    };
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    vi.mocked(command)
      .mockResolvedValueOnce(accepted)
      .mockResolvedValueOnce(drawn);
    openRoom();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Pick up and immediately play the top discard",
      }),
    );
    const hand = within(
      screen.getByRole("region", { name: "Your private hand" }),
    );
    const king = hand.getByRole("button", {
      name: "K of clubs",
    }) as HTMLButtonElement;
    const joker = hand.getByRole("button", {
      name: "Joker, 50 points",
    }) as HTMLButtonElement;
    expect(king.disabled).toBe(true);
    expect(
      king.closest(".hand-card")?.getAttribute("data-pickup-blocked"),
    ).toBe("true");
    expect(joker.disabled).toBe(false);
    fireEvent.click(hand.getByRole("button", { name: "A of clubs" }));
    fireEvent.click(joker);
    expect(
      (screen.getByRole("button", { name: "Stage meld" }) as HTMLButtonElement)
        .disabled,
    ).toBe(false);
    fireEvent.click(hand.getByRole("button", { name: "A of hearts" }));
    fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
    expect(king.disabled).toBe(false);
    expect(
      king.closest(".hand-card")?.getAttribute("data-pickup-blocked"),
    ).toBe("false");
    for (const card of hand.getAllByRole("button", { name: /^K of/ }))
      fireEvent.click(card);
    const stage = screen.getByRole<HTMLButtonElement>("button", {
      name: "Stage meld",
    });
    expect(stage.disabled).toBe(true);
    expect(document.querySelector(".meld-pile.legal-target")).toBeNull();
    expect(
      screen.queryByRole("group", { name: "Add selected cards to a pile" }),
    ).toBeNull();
    const stageControl = screen.getByRole("group", { name: "Stage meld" });
    fireEvent.mouseEnter(stageControl);
    expect(screen.getByRole("tooltip").textContent).toBe(
      "Play your meld that includes the discard first, then draw before staging more",
    );
    fireEvent.mouseLeave(stageControl);
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.focus(stageControl);
    expect(screen.getByRole("tooltip").textContent).toContain(
      "Play your meld that includes the discard first",
    );
    fireEvent.keyDown(stageControl, { key: "Escape" });
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.click(stageControl);
    expect(screen.getByRole("tooltip")).toBeTruthy();
    fireEvent.click(stage);
    expect(document.querySelectorAll(".staged-card")).toHaveLength(3);
    expect(command).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Clear draft" }));
    expect(king.disabled).toBe(true);
    for (const name of ["A of clubs", "Joker, 50 points", "A of hearts"])
      fireEvent.click(hand.getByRole("button", { name }));
    expect(stage.disabled).toBe(false);
    expect(screen.queryByRole("group", { name: "Stage meld" })).toBeNull();
    fireEvent.click(stage);
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "Play draft" })
        .disabled,
    ).toBe(false);
    await act(async () =>
      fireEvent.click(screen.getByRole("button", { name: "Play draft" })),
    );
    expect(command).toHaveBeenCalledWith(snapshot, "pickup", {
      groups: [{ cardIds: pickupIds, kind: "set" }],
    });
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "Stage meld" })
        .disabled,
    ).toBe(true);
    fireEvent.mouseEnter(screen.getByRole("group", { name: "Stage meld" }));
    expect(screen.getByRole("tooltip").textContent).toBe(
      "Draw your second card from the deck first.",
    );
    await act(async () =>
      fireEvent.click(
        screen.getByRole("button", {
          name: "Draw your second card from the deck",
        }),
      ),
    );
    expect(command).toHaveBeenCalledWith(accepted, "draw", {});
    for (const card of hand.getAllByRole("button", { name: /^K of/ }))
      fireEvent.click(card);
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "Stage meld" })
        .disabled,
    ).toBe(false);
    expect(screen.queryByRole("group", { name: "Stage meld" })).toBeNull();
    expect(document.querySelector(".meld-pile.legal-target")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
    expect(document.querySelectorAll(".staged-card")).toHaveLength(3);
    expect(command).toHaveBeenCalledTimes(2);
  },
  15000,
);

it("outlines legal existing melds as soon as the discard is selected and stages it without hand selection", async () => {
  const snapshot = fixture();
  snapshot.sides[0].opened = true;
  snapshot.discard = {
    ...snapshot.hand[0],
    id: "discard-ace",
    suit: "diamonds",
  };
  snapshot.sides[0].melds = [3, 6].map((count) => ({
    id: `aces-${count}`,
    creator: "you",
    kind: "set",
    rank: "A",
    complete: false,
    dirty: false,
    bonus: 0,
    cards: Array.from({ length: count }, (_, index) => ({
      ...snapshot.hand[0],
      id: `table-${count}-${index}`,
    })),
  }));
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Pick up and immediately play the top discard",
    }),
  );
  const target = screen.getByRole("button", {
    name: "Add selected cards to A’s",
  });
  expect(target.closest(".meld-pile")?.classList.contains("legal-target")).toBe(
    true,
  );
  expect(document.querySelectorAll(".meld-pile.legal-target")).toHaveLength(1);
  fireEvent.click(target);
  expect(document.querySelector(".meld-staged-count")?.textContent).toBe(" +1");
  expect(screen.getByRole("button", { name: "Play draft" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "A of clubs" }));
  expect(document.querySelector(".meld-pile.legal-target")).toBeNull();
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "Stage meld" })
      .disabled,
  ).toBe(true);
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "Play draft" })
      .disabled,
  ).toBe(false);
});

it("never offers the discard as an addition to a six-card pile", async () => {
  const snapshot = fixture();
  snapshot.sides[0].opened = true;
  snapshot.sides[0].melds = [
    {
      id: "six-aces",
      creator: "you",
      kind: "set",
      rank: "A",
      complete: false,
      dirty: false,
      bonus: 0,
      cards: Array.from({ length: 6 }, (_, index) => ({
        ...snapshot.hand[0],
        id: `table-ace-${index}`,
      })),
    },
  ];
  snapshot.discard = {
    ...snapshot.hand[0],
    id: "discard-ace",
    suit: "diamonds",
  };
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Pick up and immediately play the top discard",
    }),
  );
  const hand = within(
    screen.getByRole("region", { name: "Your private hand" }),
  );
  for (const ace of hand.getAllByRole("button", { name: /^A of/ }).slice(0, 2))
    fireEvent.click(ace);
  expect(
    screen.queryByRole("button", { name: "Add selected cards to A’s" }),
  ).toBeNull();
  const stack = screen.getByRole("group", { name: "A’s, 6 cards" });
  expect(
    document.getElementById(stack.getAttribute("aria-describedby")!)
      ?.textContent,
  ).toContain("cannot take the discard");
  expect(
    (screen.getByRole("button", { name: "Stage meld" }) as HTMLButtonElement)
      .disabled,
  ).toBe(false);
});

it("only highlights piles with a natural majority and includes earlier draft additions in validation", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.sides[0].opened = true;
  const eights = ["clubs", "hearts", "spades"].map((suit) => ({
    id: `table-8-${suit}`,
    rank: "8",
    suit,
    value: 5,
    wild: false,
    redThree: false,
  }));
  snapshot.sides[0].melds = [
    {
      id: "eights",
      creator: "you",
      kind: "set",
      rank: "8",
      cards: [
        ...eights,
        ...["table-two-1", "table-two-2"].map((id) => ({
          id,
          rank: "2",
          suit: "clubs",
          value: 20,
          wild: true,
          redThree: false,
        })),
      ],
      complete: false,
      dirty: true,
      bonus: 0,
    },
  ];
  snapshot.hand = [
    { ...eights[0], id: "extra-eight" },
    {
      id: "wild-two",
      rank: "2",
      suit: "hearts",
      value: 20,
      wild: true,
      redThree: false,
    },
    ...snapshot.hand,
  ];
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  const hand = within(
    await screen.findByRole("region", { name: "Your private hand" }),
  );
  fireEvent.click(hand.getByRole("button", { name: "2 of hearts" }));
  expect(
    screen.queryByRole("button", { name: /^Add selected cards to/ }),
  ).toBeNull();
  expect(screen.getByRole("button", { name: "Stage meld" })).toBeTruthy();
  fireEvent.click(hand.getByRole("button", { name: "2 of hearts" }));
  fireEvent.click(hand.getByRole("button", { name: "8 of clubs" }));
  fireEvent.click(
    screen.getByRole("button", { name: "Add selected cards to 8’s" }),
  );
  fireEvent.click(hand.getByRole("button", { name: "2 of hearts" }));
  expect(
    screen.getByRole("button", { name: "Add selected cards to 8’s" }),
  ).toBeTruthy();
  expect(
    (screen.getByRole("button", { name: "Stage meld" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  fireEvent.click(hand.getByRole("button", { name: "A of clubs" }));
  expect(
    screen.queryByRole("button", { name: /^Add selected cards to/ }),
  ).toBeNull();
});

it.each(
  [false, true].flatMap((opened) =>
    [1, 2, 3, 6].flatMap((count) =>
      (opened
        ? ["Stage meld", "Add selected cards to red threes", "Replace"]
        : ["Replace"]
      ).map((control) => ({ opened, count, control })),
    ),
  ),
)(
  "handles $count selected red threes using $control (opened: $opened)",
  async ({ opened, count, control }) => {
    const snapshot = fixture();
    snapshot.phase = "play";
    snapshot.sides[0].opened = opened;
    const reds = Array.from({ length: count }, (_, index) => ({
      id: `red-three-${index}`,
      rank: "3",
      suit: index % 2 ? "hearts" : "diamonds",
      value: -300,
      wild: false,
      redThree: true,
    }));
    snapshot.hand.push(...reds);
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    vi.mocked(command).mockResolvedValue({ ...snapshot, revision: 2 });
    openRoom();
    const hand = within(
      await screen.findByRole("region", { name: "Your private hand" }),
    );
    for (const card of hand.getAllByRole("button", {
      name: /3 of (hearts|diamonds), red three/,
    }))
      fireEvent.click(card);
    expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Replace from stack" }),
    ).toBeNull();
    expect(screen.queryByText("Red threes:")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Lay down for your side" }),
    ).toBeNull();
    const replace = screen.getByRole("button", {
      name: "Replace",
    }) as HTMLButtonElement;
    expect(replace.disabled).toBe(false);
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "Stage meld" })
        .disabled,
    ).toBe(!opened);
    if (opened && control !== "Replace") {
      const target = screen.getByRole("button", {
        name: "Add selected cards to red threes",
      });
      expect(target.closest(".legal-target")).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: control }));
      expect(command).not.toHaveBeenCalled();
      expect(hand.getAllByRole("button", { name: /red three/ })).toHaveLength(
        count,
      );
      expect(
        screen.getByRole("group", { name: "Staged draft" }).textContent,
      ).not.toContain("-300");
      fireEvent.click(screen.getByRole("button", { name: "Play draft" }));
      await waitFor(() =>
        expect(command).toHaveBeenCalledWith(snapshot, "meld", {
          groups: [
            {
              cardIds: expect.arrayContaining(reds.map((card) => card.id)),
              redThree: true,
            },
          ],
        }),
      );
    } else {
      if (!opened) {
        expect(
          screen.queryByRole("button", {
            name: "Add selected cards to red threes",
          }),
        ).toBeNull();
        expect(
          screen.getByText(
            "Complete your side’s opening meld to lay down red threes.",
          ),
        ).toBeTruthy();
      }
      fireEvent.click(replace);
      await waitFor(() =>
        expect(command).toHaveBeenCalledWith(snapshot, "red_three", {
          cardIds: expect.arrayContaining(reds.map((card) => card.id)),
          expose: false,
        }),
      );
    }
    if (control === "Replace")
      expect(vi.mocked(command).mock.calls[0][2]?.cardIds).toHaveLength(count);
  },
);

it("only offers red-three actions when every selected card is a red three", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.sides[0].opened = true;
  snapshot.hand.push(
    ...["diamonds", "hearts"].map((suit) => ({
      id: `red-${suit}`,
      rank: "3",
      suit,
      value: -300,
      wild: false,
      redThree: true,
    })),
  );
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  const hand = within(
    await screen.findByRole("region", { name: "Your private hand" }),
  );
  fireEvent.click(
    hand.getByRole("button", { name: "3 of diamonds, red three" }),
  );
  fireEvent.click(hand.getByRole("button", { name: "3 of hearts, red three" }));
  expect(
    screen.getByRole("button", { name: "Add selected cards to red threes" }),
  ).toBeTruthy();
  fireEvent.click(hand.getByRole("button", { name: "A of clubs" }));
  expect(
    screen.queryByRole("button", { name: "Add selected cards to red threes" }),
  ).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Replace from stack" }),
  ).toBeNull();
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "Stage meld" })
      .disabled,
  ).toBe(true);
  expect(
    (screen.getByRole("button", { name: "Discard" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  fireEvent.click(
    hand.getByRole("button", { name: "3 of diamonds, red three" }),
  );
  fireEvent.click(hand.getByRole("button", { name: "3 of hearts, red three" }));
  expect(
    (screen.getByRole("button", { name: "Discard" }) as HTMLButtonElement)
      .disabled,
  ).toBe(false);
  expect(screen.queryByRole("button", { name: "Replace" })).toBeNull();
});

it.each([1, 2, 3, 4])(
  "stages a single red three onto an existing pile of %i without changing it before Play draft",
  async (count) => {
    const snapshot = fixture();
    snapshot.phase = "play";
    snapshot.sides[0].opened = true;
    const red = {
      id: "selected-red",
      rank: "3",
      suit: "hearts",
      value: -300,
      wild: false,
      redThree: true,
    };
    snapshot.hand.push(red);
    snapshot.players[0].redThrees = Array.from(
      { length: count },
      (_, index) => ({ ...red, id: `old-red-${index}` }),
    );
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    openRoom();
    const hand = within(
      await screen.findByRole("region", { name: "Your private hand" }),
    );
    fireEvent.click(
      hand.getByRole("button", { name: "3 of hearts, red three" }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Add selected cards to red threes" }),
    );
    const reds = screen.getByRole("group", { name: "Red threes" });
    expect(reds.querySelectorAll(".card")).toHaveLength(count);
    expect(reds.textContent).toContain(`${count} +1`);
    expect(command).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Clear draft" }));
    expect(reds.textContent).not.toContain("+1");
    expect(
      hand
        .getByRole("button", { name: "3 of hearts, red three" })
        .hasAttribute("disabled"),
    ).toBe(false);
  },
);

it("plays red threes and normal melds together without counting reds toward the meld total", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.sides[0].opened = true;
  snapshot.hand.push({
    id: "red-three",
    rank: "3",
    suit: "hearts",
    value: -300,
    wild: false,
    redThree: true,
  });
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  vi.mocked(command).mockResolvedValue({ ...snapshot, revision: 2 });
  openRoom();
  const hand = within(
    await screen.findByRole("region", { name: "Your private hand" }),
  );
  fireEvent.click(hand.getByRole("button", { name: "3 of hearts, red three" }));
  fireEvent.click(
    screen.getByRole("button", { name: "Add selected cards to red threes" }),
  );
  for (const ace of hand.getAllByRole("button", { name: /^A of/ }))
    fireEvent.click(ace);
  fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
  expect(
    screen.getByRole("group", { name: "Staged draft" }).textContent,
  ).toContain("1 new meld + 1 card added");
  expect(screen.getByLabelText("60 points")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Play draft" }));
  await waitFor(() =>
    expect(command).toHaveBeenCalledWith(snapshot, "meld", {
      groups: [
        { cardIds: ["red-three"], redThree: true },
        { cardIds: ["ace-clubs", "ace-hearts", "ace-spades"], kind: "set" },
      ],
    }),
  );
});

it("does not offer a red-three target while browsing another board", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.sides[0].opened = true;
  snapshot.hand.push({
    id: "red-three",
    rank: "3",
    suit: "hearts",
    value: -300,
    wild: false,
    redThree: true,
  });
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  const hand = within(
    await screen.findByRole("region", { name: "Your private hand" }),
  );
  fireEvent.click(hand.getByRole("button", { name: "3 of hearts, red three" }));
  expect(
    screen.getByRole("button", { name: "Add selected cards to red threes" }),
  ).toBeTruthy();
  fireEvent.click(
    screen.getByRole("button", { name: /^View Poppy’s board, 0 points/ }),
  );
  expect(
    screen.queryByRole("button", { name: "Add selected cards to red threes" }),
  ).toBeNull();
  expect(command).not.toHaveBeenCalled();
});

it("keeps a staged opening intact when selecting and clearing a red three", async () => {
  const snapshot = fixture();
  snapshot.phase = "play";
  snapshot.hand.push({
    id: "red-three",
    rank: "3",
    suit: "hearts",
    value: -300,
    wild: false,
    redThree: true,
  });
  vi.mocked(getRoom).mockResolvedValue(snapshot);
  openRoom();
  const hand = within(
    await screen.findByRole("region", { name: "Your private hand" }),
  );
  for (const ace of hand.getAllByRole("button", { name: /^A of/ }))
    fireEvent.click(ace);
  fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
  fireEvent.click(hand.getByRole("button", { name: "3 of hearts, red three" }));
  const replace = screen.getByRole("button", {
    name: "Replace",
  }) as HTMLButtonElement;
  expect(replace.disabled).toBe(false);
  expect(command).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "clear selection" }));
  expect(hand.queryAllByRole("button", { pressed: true })).toHaveLength(0);
  expect(screen.queryByRole("button", { name: "clear selection" })).toBeNull();
  expect(screen.getByText("Select cards to play")).toBeTruthy();
  expect(command).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Play draft" })).toBeTruthy();
});

it.each(
  [false, true].flatMap((opened) =>
    [1, 2].flatMap((count) =>
      [false, true].map((reduced) => ({ opened, count, reduced })),
    ),
  ),
)(
  "preserves and plays a staged draft after replacing $count red threes (opened: $opened, reduced motion: $reduced)",
  async ({ opened, count, reduced }) => {
    vi.useFakeTimers();
    vi.mocked(window.matchMedia).mockImplementation(
      (query) =>
        ({
          matches: reduced && query === "(prefers-reduced-motion: reduce)",
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
        }) as unknown as MediaQueryList,
    );
    const snapshot = fixture();
    snapshot.phase = "play";
    snapshot.sides[0].opened = opened;
    const reds = Array.from({ length: count }, (_, i) => ({
      id: `red-${i}`,
      rank: "3",
      suit: i ? "diamonds" : "hearts",
      value: -300,
      wild: false,
      redThree: true,
    }));
    const aces = [...snapshot.hand];
    snapshot.hand.push(...reds);
    const replacements = reds.map((card, i) => ({
      ...card,
      id: `replacement-${i}`,
      rank: "K",
      value: 10,
      redThree: false,
    }));
    const replaced: Snapshot = {
      ...snapshot,
      revision: 2,
      token: "reds-replaced",
      hand: [...aces, ...replacements],
      discard: reds[count - 1],
      discardCount: count,
      stockCount: snapshot.stockCount - count,
    };
    vi.mocked(getRoom).mockResolvedValue(snapshot);
    vi.mocked(command)
      .mockResolvedValueOnce(replaced)
      .mockResolvedValueOnce({ ...replaced, revision: 3 });
    await act(async () => openRoom());
    const hand = screen.getByRole("region", { name: "Your private hand" });
    for (const ace of within(hand).getAllByRole("button", { name: /^A of/ }))
      fireEvent.click(ace);
    fireEvent.click(screen.getByRole("button", { name: "Stage meld" }));
    for (const red of within(hand).getAllByRole("button", {
      name: /red three/,
    }))
      fireEvent.click(red);
    const replace = screen.getByRole<HTMLButtonElement>("button", {
      name: "Replace",
    });
    expect(replace.disabled).toBe(false);
    await act(async () => fireEvent.click(replace));
    expect(command).toHaveBeenCalledExactlyOnceWith(snapshot, "red_three", {
      cardIds: expect.arrayContaining(reds.map((card) => card.id)),
      expose: false,
    });
    expect(hand.querySelectorAll(".staged-card")).toHaveLength(3);
    expect(
      within(hand).queryAllByRole("button", { pressed: true }),
    ).toHaveLength(0);
    await act(async () =>
      vi.advanceTimersByTime(
        RED_REPLACEMENT_MS + DRAW_FLIGHT_MS + (count - 1) * DRAW_STAGGER_MS,
      ),
    );
    expect(
      screen.getByRole("group", { name: "Staged draft" }).textContent,
    ).toContain("1 new meld");
    const play = screen.getByRole<HTMLButtonElement>("button", {
      name: "Play draft",
    });
    expect(play.disabled).toBe(false);
    expect(
      screen.getByLabelText(
        opened ? "60 points" : "60 points, 50 points to open",
      ),
    ).toBeTruthy();
    expect(
      within(hand).queryByRole("button", { name: /red three/ }),
    ).toBeNull();
    expect(within(hand).getAllByRole("button", { name: /^K of/ })).toHaveLength(
      count,
    );
    fireEvent.click(within(hand).getAllByRole("button", { name: /^K of/ })[0]);
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "Discard" })
        .disabled,
    ).toBe(true);
    await act(async () => fireEvent.click(play));
    expect(command).toHaveBeenLastCalledWith(replaced, "meld", {
      groups: [{ cardIds: aces.map((card) => card.id), kind: "set" }],
    });
  },
);

it("retries auto-settlement after dismissing a transient scoring error banner", async () => {
  vi.useFakeTimers();
  const base = fixture();
  const scoringSnap: Snapshot = {
    ...base,
    phase: "scoring",
    scoring: {
      team: 0,
      debt: 10,
      remaining: 0,
      canceled: [],
      usedPiles: [],
      broken: [],
      confirmed: false,
      revision: 1,
      reason: "Round ended",
      confirmedSides: [],
      debtBreakdown: [],
      redThreeQualified: false,
      options: [],
      score: {
        team: 0,
        cards: 0,
        debt: 10,
        redThrees: 0,
        redCredit: 0,
        books: 0,
        goingOut: 0,
        total: -10,
        canceled: [],
        lostBooks: 0,
        broken: [],
        uncovered: 0,
      },
    },
  };
  const confirmed: Snapshot = {
    ...scoringSnap,
    revision: 2,
    phase: "round_over",
    scoring: null,
    history: [
      {
        round: 1,
        reason: "Round ended",
        scores: [scoringSnap.scoring!.score],
      },
    ],
  };
  vi.mocked(getRoom).mockResolvedValue(scoringSnap);
  vi.mocked(command)
    .mockRejectedValueOnce(new Error("Temporary network error"))
    .mockResolvedValueOnce(confirmed);
  await act(async () => openRoom());
  expect(command).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("alert").textContent).toContain(
    "Temporary network error",
  );
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Dismiss message" }));
  });
  expect(command).toHaveBeenCalledTimes(2);
  expect(command).toHaveBeenLastCalledWith(scoringSnap, "score_confirm", {});
});

it("clamps the viewed board index when sides shrink after a concession", async () => {
  const base = fixture();
  const six = {
    ...base,
    capacity: 6,
    scoringMode: "individual" as const,
    players: Array.from({ length: 6 }, (_, i) => ({
      ...base.players[i ? 1 : 0],
      id: i ? `p${i}` : "you",
      name: i ? `Player ${i}` : "You",
      team: i,
      bot: i > 0,
    })),
    sides: Array.from({ length: 6 }, (_, i) => ({
      ...base.sides[0],
      id: i,
      name: i ? `Player ${i}` : "You",
    })),
  };
  const five = {
    ...six,
    revision: 2,
    token: "after-concede",
    capacity: 5,
    players: six.players.slice(0, 5),
    sides: six.sides.slice(0, 5),
  };
  const handlers: Record<string, () => void> = {};
  ioMock.mockReturnValueOnce({
    on: vi.fn((event: string, cb: () => void) => {
      handlers[event] = cb;
    }),
    emit: vi.fn(),
    disconnect: vi.fn(),
    connect: vi.fn(),
    active: true,
  });
  vi.mocked(getRoom).mockResolvedValueOnce(six).mockResolvedValueOnce(five);
  await act(async () => openRoom());
  fireEvent.click(screen.getByRole("button", { name: "View Player 5’s board" }));
  expect(screen.getByText(/6 \/ 6/)).toBeTruthy();
  await act(async () => {
    handlers["handandfoot:updated"]?.();
  });
  expect(screen.getByText(/5 \/ 5/)).toBeTruthy();
  expect(screen.queryByText(/6 \/ 5/)).toBeNull();
  expect(
    screen
      .getByRole("button", { name: "View Player 4’s board" })
      .getAttribute("aria-pressed"),
  ).toBe("true");
});

it("refreshes socket CSRF credentials dynamically on connect_error reconnect", async () => {
  vi.useFakeTimers();
  const handlers: Record<string, () => void> = {};
  const fakeSocket = {
    on: vi.fn((event: string, cb: () => void) => {
      handlers[event] = cb;
    }),
    emit: vi.fn(),
    disconnect: vi.fn(),
    connect: vi.fn(),
    active: false,
  };
  let capturedAuth: ((done: (data: Record<string, unknown>) => void) => void) | undefined;
  ioMock.mockImplementationOnce(
    (_ns?: string, opts?: { auth?: (done: (data: Record<string, unknown>) => void) => void }) => {
      capturedAuth = opts?.auth;
      return fakeSocket;
    },
  );
  vi.mocked(socketCredentials)
    .mockResolvedValueOnce({ csrf: "old-csrf" })
    .mockResolvedValueOnce({ csrf: "fresh-csrf" });
  vi.mocked(getRoom).mockResolvedValue(fixture());
  await act(async () => openRoom());
  expect(typeof capturedAuth).toBe("function");
  const firstDone = vi.fn();
  await act(async () => {
    capturedAuth!(firstDone);
  });
  expect(firstDone).toHaveBeenCalledWith({ csrf: "old-csrf" });
  expect(socketCredentials).toHaveBeenLastCalledWith(false);

  act(() => {
    handlers["connect_error"]?.();
  });
  act(() => {
    vi.advanceTimersByTime(2000);
  });
  expect(fakeSocket.connect).toHaveBeenCalledTimes(1);
  const secondDone = vi.fn();
  await act(async () => {
    capturedAuth!(secondDone);
  });
  expect(socketCredentials).toHaveBeenLastCalledWith(true);
  expect(secondDone).toHaveBeenCalledWith({ csrf: "fresh-csrf" });
});

it("renders other human players' profile icons on the round score sheet", async () => {
  const base = fixture();
  const finished: Snapshot = {
    ...base,
    phase: "finished",
    playMode: "online",
    winners: [1],
    players: [
      { ...base.players[0], id: "you", name: "You", team: 0, bot: false, profileIcon: "cat" },
      { ...base.players[1], id: "friend", name: "Friend", team: 1, bot: false, profileIcon: "dog" },
    ],
    sides: [
      { ...base.sides[0], id: 0, name: "You", score: 5000 },
      { ...base.sides[1], id: 1, name: "Friend", score: 10200 },
    ],
    history: [
      {
        round: 1,
        reason: "Friend went out first.",
        scores: [
          { team: 0, cards: 500, debt: 0, redThrees: 0, redCredit: 0, books: 500, goingOut: 0, total: 1000, canceled: [], lostBooks: 0, broken: [], uncovered: 0 },
          { team: 1, cards: 700, debt: 0, redThrees: 0, redCredit: 0, books: 500, goingOut: 100, total: 1300, canceled: [], lostBooks: 0, broken: [], uncovered: 0 },
        ],
      },
    ],
  };
  vi.mocked(getRoom).mockResolvedValue(finished);
  await act(async () => openRoom());
  const dialog = screen.getByRole("dialog", { name: "Score sheet" });
  await waitFor(() => {
    const paths = Array.from(dialog.querySelectorAll("svg path")).map((node) =>
      node.getAttribute("d"),
    );
    expect(paths).toContain(profileIcons.dog.paths[0]);
    expect(paths).toContain(profileIcons.cat.paths[0]);
  });
});

it("pauses the 3-second fallback poll while Socket.IO is connected and resumes on disconnect", async () => {
  vi.useFakeTimers();
  const handlers: Record<string, () => void> = {};
  const fakeSocket = {
    on: vi.fn((event: string, cb: () => void) => {
      handlers[event] = cb;
    }),
    emit: vi.fn(
      (
        event: string,
        _payload?: unknown,
        ack?: (reply: { ok?: boolean; error?: string }) => void,
      ) => {
        if (event === "handandfoot:subscribe") ack?.({ ok: true });
      },
    ),
    disconnect: vi.fn(),
    connect: vi.fn(),
    active: true,
  };
  ioMock.mockReturnValueOnce(fakeSocket);
  vi.mocked(getRoom).mockClear();
  vi.mocked(getRoom).mockResolvedValue(fixture());
  await act(async () => openRoom());
  expect(getRoom).toHaveBeenCalledTimes(1);

  // Before connect, fallback polling runs every 3 seconds.
  await act(async () => {
    vi.advanceTimersByTime(3000);
  });
  expect(getRoom).toHaveBeenCalledTimes(2);

  // On connect + clean subscribe ack, one immediate sync runs and 3-second fallback polls pause.
  await act(async () => {
    handlers["connect"]?.();
  });
  expect(getRoom).toHaveBeenCalledTimes(3);
  await act(async () => {
    vi.advanceTimersByTime(9000);
  });
  expect(getRoom).toHaveBeenCalledTimes(3);

  // On disconnect, fallback polling resumes.
  await act(async () => {
    handlers["disconnect"]?.();
  });
  await act(async () => {
    vi.advanceTimersByTime(3000);
  });
  expect(getRoom).toHaveBeenCalledTimes(4);
});

it("keeps fallback polling active and retries subscribing when handandfoot:subscribe returns an error", async () => {
  vi.useFakeTimers();
  const handlers: Record<string, () => void> = {};
  let connected = false;
  let subscribeCallsAfterConnect = 0;
  const fakeSocket = {
    on: vi.fn((event: string, cb: () => void) => {
      handlers[event] = cb;
    }),
    emit: vi.fn(
      (
        event: string,
        _payload?: unknown,
        ack?: (reply: { ok?: boolean; error?: string }) => void,
      ) => {
        if (event === "handandfoot:subscribe" && connected) {
          subscribeCallsAfterConnect += 1;
          ack?.(
            subscribeCallsAfterConnect === 1
              ? { error: "Please slow down and try again." }
              : { ok: true },
          );
        }
      },
    ),
    disconnect: vi.fn(),
    connect: vi.fn(),
    active: true,
  };
  ioMock.mockReturnValueOnce(fakeSocket);
  vi.mocked(getRoom).mockClear();
  vi.mocked(getRoom).mockResolvedValue(fixture());
  await act(async () => openRoom());
  expect(getRoom).toHaveBeenCalledTimes(1);

  // First subscribe returns an error: polling must stay active and connection remains reconnecting.
  connected = true;
  await act(async () => {
    handlers["connect"]?.();
  });
  expect(subscribeCallsAfterConnect).toBe(1);
  expect(getRoom).toHaveBeenCalledTimes(2);
  expect(screen.getByText(/Reconnecting live updates/)).toBeTruthy();

  // After 3 seconds, both the fallback poll and subscribe retry run; retry succeeds and pauses polling.
  await act(async () => {
    vi.advanceTimersByTime(3000);
  });
  expect(subscribeCallsAfterConnect).toBe(2);
  const callsAfterRetry = vi.mocked(getRoom).mock.calls.length;
  expect(callsAfterRetry).toBeGreaterThanOrEqual(3);
  expect(screen.queryByText(/Reconnecting live updates/)).toBeNull();

  // Once subscribed cleanly, further 3-second intervals stay paused.
  await act(async () => {
    vi.advanceTimersByTime(9000);
  });
  expect(getRoom).toHaveBeenCalledTimes(callsAfterRetry);
});

it("surfaces rematch errors inside the score sheet modal and allows dismissing them", async () => {
  const base = fixture();
  const finished: Snapshot = {
    ...base,
    phase: "finished",
    playMode: "online",
    hostId: base.viewerId,
    winners: [0],
    history: [
      {
        round: 1,
        reason: "You went out first.",
        scores: [
          { team: 0, cards: 500, debt: 0, redThrees: 0, redCredit: 0, books: 500, goingOut: 100, total: 1100, canceled: [], lostBooks: 0, broken: [], uncovered: 0 },
          { team: 1, cards: 300, debt: 0, redThrees: 0, redCredit: 0, books: 0, goingOut: 0, total: 300, canceled: [], lostBooks: 0, broken: [], uncovered: 0 },
        ],
      },
    ],
  };
  vi.mocked(getRoom).mockResolvedValue(finished);
  vi.mocked(command).mockRejectedValueOnce(
    new Error("Please wait before starting another game."),
  );
  await act(async () => openRoom());
  const dialog = screen.getByRole("dialog", { name: "Score sheet" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Play Again" }));
  const alert = await within(dialog).findByRole("alert");
  expect(alert.textContent).toContain(
    "Please wait before starting another game.",
  );
  fireEvent.click(within(alert).getByRole("button", { name: "Dismiss message" }));
  expect(within(dialog).queryByRole("alert")).toBeNull();
});

it("surfaces concede errors inside the concede dialog even when viewing another player's board", async () => {
  const source = fixture();
  source.playMode = "online";
  vi.mocked(getRoom).mockResolvedValue(source);
  vi.mocked(command).mockRejectedValueOnce(
    new Error("Could not concede right now."),
  );
  await act(async () => openRoom());
  fireEvent.click(screen.getByRole("button", { name: "View Poppy’s board" }));
  fireEvent.click(screen.getByLabelText("Game information and scores"));
  fireEvent.click(screen.getByRole("button", { name: "Concede" }));
  const dialog = screen.getByRole("dialog", { name: "Concede" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Concede" }));
  const alert = await within(dialog).findByRole("alert");
  expect(alert.textContent).toContain("Could not concede right now.");
  // Closing the dialog while still viewing Poppy's board keeps the error visible on the board.
  fireEvent.click(within(dialog).getByRole("button", { name: "Stay" }));
  expect(screen.queryByRole("dialog", { name: "Concede" })).toBeNull();
  const boardAlert = screen.getByRole("alert");
  expect(boardAlert.textContent).toContain("Could not concede right now.");
  fireEvent.click(
    within(boardAlert).getByRole("button", { name: "Dismiss message" }),
  );
  expect(screen.queryByRole("alert")).toBeNull();
});

it("shows live desktop spectators on multiplayer tables, updates via socket events, and hides in practice", async () => {
  const handlers: Record<string, (payload?: unknown) => void> = {};
  ioMock.mockImplementationOnce(() => ({
    on: vi.fn((event: string, fn: (payload?: unknown) => void) => {
      handlers[event] = fn;
    }),
    emit: vi.fn(),
    disconnect: vi.fn(),
    connect: vi.fn(),
    active: true,
  }));

  const online = fixture();
  online.playMode = "online";
  online.spectators = {
    users: [{ name: "Emily", icon: "cat", you: false }],
    guestCount: 0,
  };
  vi.mocked(getRoom).mockResolvedValue(online);
  await act(async () => openRoom());

  const trigger = await screen.findByRole("button", {
    name: "1 spectator watching",
  });
  expect(trigger.textContent).toBe("1");

  // Live socket update adds another signed-in spectator and a guest.
  act(() => {
    handlers["handandfoot:spectators"]?.({
      code: online.code,
      spectators: {
        users: [
          { name: "Emily", icon: "cat", you: false },
          { name: "Noah", icon: "crown", you: true },
        ],
        guestCount: 1,
      },
    });
  });

  const updated = screen.getByRole("button", { name: "3 spectators watching" });
  expect(updated.textContent).toBe("3");
  fireEvent.click(updated);
  const dialog = await screen.findByRole("dialog", { name: "Watching (3)" });
  expect(within(dialog).getByText("Emily")).toBeTruthy();
  expect(within(dialog).getByText("Noah")).toBeTruthy();
  expect(within(dialog).getByText("you")).toBeTruthy();
  expect(within(dialog).getByText("1 guest")).toBeTruthy();
  expect(dialog.textContent).not.toMatch(/signed out/i);

  // Socket update back to 0 spectators hides the control cleanly.
  act(() => {
    handlers["handandfoot:spectators"]?.({
      code: online.code,
      spectators: { users: [], guestCount: 0 },
    });
  });
  expect(screen.queryByRole("button", { name: /spectator/i })).toBeNull();
});

it("never renders the spectator box on practice tables", async () => {
  const practice = fixture();
  practice.playMode = "practice";
  practice.spectators = {
    users: [{ name: "Emily", icon: "cat", you: false }],
    guestCount: 0,
  };
  vi.mocked(getRoom).mockResolvedValue(practice);
  await act(async () => openRoom());
  await screen.findByRole("region", { name: "Your private hand" });
  expect(screen.queryByRole("button", { name: /spectator/i })).toBeNull();
});

it("disconnects the room socket and stops polling when SEAT_REMOVED sets removed", async () => {
  vi.useFakeTimers();
  const handlers: Record<string, (payload?: unknown) => void> = {};
  const disconnect = vi.fn();
  ioMock.mockReturnValueOnce({
    on: vi.fn((event: string, fn: (payload?: unknown) => void) => {
      handlers[event] = fn;
    }),
    emit: vi.fn(),
    disconnect,
    connect: vi.fn(),
    active: true,
  });

  const lobby = { ...fixture(), playMode: "online" as const, phase: "lobby" as const };
  vi.mocked(getRoom).mockClear();
  vi.mocked(getRoom)
    .mockResolvedValueOnce(lobby)
    .mockRejectedValueOnce(
      new GameApiError("The host removed you from this lobby.", 403, "SEAT_REMOVED"),
    );

  await act(async () => openRoom());
  expect(getRoom).toHaveBeenCalledTimes(1);

  await act(async () => {
    handlers["handandfoot:updated"]?.();
  });
  expect(screen.getByText("The host removed you from this lobby.")).toBeTruthy();
  expect(disconnect).toHaveBeenCalledTimes(1);

  const callsAfterRemoval = vi.mocked(getRoom).mock.calls.length;
  await act(async () => {
    vi.advanceTimersByTime(9000);
    handlers["handandfoot:updated"]?.();
  });
  expect(getRoom).toHaveBeenCalledTimes(callsAfterRemoval);
});

it("preserves fresher spectator socket updates across in-flight commands, turn_ready acks, and rejected stale snapshots", async () => {
  const handlers: Record<string, (payload?: unknown) => void> = {};
  ioMock.mockReturnValueOnce({
    on: vi.fn((event: string, fn: (payload?: unknown) => void) => {
      handlers[event] = fn;
    }),
    emit: vi.fn(),
    disconnect: vi.fn(),
    connect: vi.fn(),
    active: true,
  });

  const initial: Snapshot = {
    ...fixture(),
    playMode: "online",
    revision: 5,
    spectators: {
      users: [{ name: "Alice", icon: "cat", you: false }],
      guestCount: 0,
    },
  };
  let resolveDraw!: (snap: Snapshot) => void;
  vi.mocked(getRoom).mockReset();
  vi.mocked(getRoom).mockResolvedValueOnce(initial);
  vi.mocked(command).mockReset();
  vi.mocked(command).mockImplementationOnce(
    () =>
      new Promise<Snapshot>((resolve) => {
        resolveDraw = resolve;
      }),
  );

  await act(async () => openRoom());
  expect(
    (await screen.findByRole("button", { name: "1 spectator watching" }))
      .textContent,
  ).toBe("1");

  // Trigger a command ("draw"); while it is in flight, a newer socket spectators event arrives.
  fireEvent.click(screen.getByRole("button", { name: /Draw 2 cards/i }));
  act(() => {
    handlers["handandfoot:spectators"]?.({
      code: initial.code,
      spectators: {
        users: [
          { name: "Alice", icon: "cat", you: false },
          { name: "Bob", icon: "crown", you: false },
        ],
        guestCount: 0,
      },
    });
  });
  expect(
    screen.getByRole("button", { name: "2 spectators watching" }).textContent,
  ).toBe("2");

  // In-flight command resolves with older pre-event spectators; must not revert live count.
  await act(async () => {
    resolveDraw({
      ...initial,
      revision: 6,
      phase: "play",
      spectators: initial.spectators,
    });
  });
  expect(
    screen.getByRole("button", { name: "2 spectators watching" }).textContent,
  ).toBe("2");

  // A stale refresh (revision 4 < 6) with empty spectators must be rejected without touching spectators.
  vi.mocked(getRoom).mockResolvedValueOnce({
    ...initial,
    revision: 4,
    spectators: { users: [], guestCount: 0 },
  });
  await act(async () => {
    handlers["handandfoot:updated"]?.();
  });
  expect(
    screen.getByRole("button", { name: "2 spectators watching" }).textContent,
  ).toBe("2");

  // A turn_ready acknowledgement with older spectators must also preserve fresher live spectators.
  let resolveTurnReady!: (snap: Snapshot) => void;
  vi.mocked(command).mockImplementationOnce(
    () =>
      new Promise<Snapshot>((resolve) => {
        resolveTurnReady = resolve;
      }),
  );
  vi.mocked(getRoom).mockResolvedValueOnce({
    ...initial,
    revision: 7,
    phase: "draw",
    turnPresentation: { id: "tp-1", ready: [], complete: false },
    spectators: {
      users: [
        { name: "Alice", icon: "cat", you: false },
        { name: "Bob", icon: "crown", you: false },
      ],
      guestCount: 0,
    },
  });
  await act(async () => {
    handlers["handandfoot:updated"]?.();
  });
  await waitFor(() =>
    expect(command).toHaveBeenCalledWith(
      expect.objectContaining({ revision: 7 }),
      "turn_ready",
      { presentationId: "tp-1" },
    ),
  );
  act(() => {
    handlers["handandfoot:spectators"]?.({
      code: initial.code,
      spectators: {
        users: [
          { name: "Alice", icon: "cat", you: false },
          { name: "Bob", icon: "crown", you: false },
        ],
        guestCount: 1,
      },
    });
  });
  expect(
    screen.getByRole("button", { name: "3 spectators watching" }).textContent,
  ).toBe("3");
  await act(async () => {
    resolveTurnReady({
      ...initial,
      revision: 8,
      turnPresentation: { id: "tp-1", ready: ["you"], complete: true },
      spectators: initial.spectators,
    });
  });
  expect(
    screen.getByRole("button", { name: "3 spectators watching" }).textContent,
  ).toBe("3");
});

it("shows 'Your turn' immediately during a pending turn handoff instead of flashing the player's username", async () => {
  const initial = fixture();
  initial.players[0].name = "shmemcat";
  initial.actorId = initial.viewerId;
  initial.phase = "draw";
  initial.message =
    "shmemcat’s turn. Draw from the stack or play the top discard.";
  initial.turnPresentation = { id: "tp-turn", ready: [], complete: false };

  let resolveTurnReady!: (snap: Snapshot) => void;
  vi.mocked(command).mockImplementationOnce(
    () =>
      new Promise<Snapshot>((resolve) => {
        resolveTurnReady = resolve;
      }),
  );
  vi.mocked(getRoom).mockResolvedValue(initial);
  openRoom();

  const draw = (await screen.findByRole("button", {
    name: "Draw 2 cards from the stack",
  })) as HTMLButtonElement;
  expect(draw.disabled).toBe(true);
  expect(document.querySelector(".turn-message")?.textContent).toBe(
    "Your turn. Draw 2 cards, or play the top discard.",
  );

  await waitFor(() =>
    expect(command).toHaveBeenCalledWith(initial, "turn_ready", {
      presentationId: "tp-turn",
    }),
  );
  expect(document.querySelector(".turn-message")?.textContent).toBe(
    "Your turn. Draw 2 cards, or play the top discard.",
  );

  await act(async () => {
    resolveTurnReady({
      ...initial,
      revision: initial.revision + 1,
      turnPresentation: {
        id: "tp-turn",
        ready: [initial.viewerId],
        complete: true,
      },
    });
  });
  expect(draw.disabled).toBe(false);
  expect(document.querySelector(".turn-message")?.textContent).toBe(
    "Your turn. Draw 2 cards, or play the top discard.",
  );
});

it("uses compact desktop CSS variables for open and closed red-three stacks", async () => {
  const red = (id: string) => ({
    id,
    rank: "3",
    suit: "hearts" as const,
    value: -300,
    wild: false,
    redThree: true,
  });

  // Open red-three pile with 2 reds (uncompressed).
  const openTwo = fixture();
  openTwo.phase = "play";
  openTwo.players[0].redThrees = [red("r1"), red("r2")];
  vi.mocked(getRoom).mockResolvedValue(openTwo);
  const { unmount } = render(
    <MemoryRouter initialEntries={["/room/REVIEW"]}>
      <Routes>
        <Route path="/room/:code" element={<Room />} />
      </Routes>
    </MemoryRouter>,
  );
  const redGroup = await screen.findByRole("group", { name: "Red threes" });
  const layers = redGroup.querySelector<HTMLElement>(".meld-card-layers");
  expect(layers?.style.getPropertyValue("--stack-height")).toBe(
    "calc(var(--meld-card-h, 106px) + 1 * var(--meld-layer-step, 25px))",
  );
  const layerEls = redGroup.querySelectorAll<HTMLElement>(".meld-card-layer");
  expect(layerEls[1]?.style.top).toBe(
    "calc(1 * var(--meld-layer-step, 25px))",
  );
  unmount();

  // Closed red-three pile with 3 reds uses --hf-closed-card-w.
  const closedThree = fixture();
  closedThree.phase = "play";
  closedThree.players[0].redThrees = [red("r1"), red("r2"), red("r3")];
  vi.mocked(getRoom).mockResolvedValue(closedThree);
  openRoom();
  const closedGroup = await screen.findByRole("group", { name: "Red threes" });
  const closedButton = closedGroup.querySelector<HTMLButtonElement>(
    "button.red-three-stack",
  );
  expect(closedButton?.style.width).toBe(
    "calc(var(--hf-closed-card-w, 62px) + 6px)",
  );
});

it("re-runs refresh when handandfoot:updated arrives while a refresh is in flight and skips follow-up after SEAT_REMOVED", async () => {
  const handlers: Record<string, (payload?: unknown) => void> = {};
  const disconnect = vi.fn();
  ioMock.mockReturnValueOnce({
    on: vi.fn((event: string, fn: (payload?: unknown) => void) => {
      handlers[event] = fn;
    }),
    emit: vi.fn(
      (
        event: string,
        _payload?: unknown,
        ack?: (reply: { ok?: boolean; error?: string }) => void,
      ) => {
        if (event === "handandfoot:subscribe") ack?.({ ok: true });
      },
    ),
    disconnect,
    connect: vi.fn(),
    active: true,
  });

  const rev1: Snapshot = {
    ...fixture(),
    playMode: "online",
    revision: 1,
    stockCount: 100,
  };
  const rev2: Snapshot = {
    ...rev1,
    revision: 2,
    stockCount: 94,
  };
  const rev3: Snapshot = {
    ...rev1,
    revision: 3,
    stockCount: 88,
  };

  let resolveInFlight!: (snap: Snapshot) => void;
  let rejectRemoval!: (err: Error) => void;

  vi.mocked(getRoom).mockReset();
  vi.mocked(getRoom)
    .mockResolvedValueOnce(rev1)
    .mockResolvedValueOnce(rev1)
    .mockImplementationOnce(
      () =>
        new Promise<Snapshot>((resolve) => {
          resolveInFlight = resolve;
        }),
    )
    .mockResolvedValueOnce(rev3)
    .mockImplementationOnce(
      () =>
        new Promise<Snapshot>((_resolve, reject) => {
          rejectRemoval = reject;
        }),
    );

  await act(async () => openRoom());
  expect(getRoom).toHaveBeenCalledTimes(1);

  // Connect live socket so 3-second polling fallback is paused.
  await act(async () => {
    handlers["connect"]?.();
  });
  expect(getRoom).toHaveBeenCalledTimes(2);

  // First update starts an in-flight refresh (call #3); while in flight, another update arrives.
  act(() => {
    handlers["handandfoot:updated"]?.();
  });
  expect(getRoom).toHaveBeenCalledTimes(3);
  act(() => {
    handlers["handandfoot:updated"]?.();
  });
  expect(getRoom).toHaveBeenCalledTimes(3);

  // Resolving call #3 with rev2 must automatically trigger call #4 and catch up to rev3.
  await act(async () => {
    resolveInFlight(rev2);
  });
  await waitFor(() => expect(getRoom).toHaveBeenCalledTimes(4));
  expect(await screen.findByText("88")).toBeTruthy();

  // If an in-flight refresh fails with SEAT_REMOVED while another update arrived,
  // removedRef prevents a spurious follow-up refresh.
  act(() => {
    handlers["handandfoot:updated"]?.();
  });
  expect(getRoom).toHaveBeenCalledTimes(5);
  act(() => {
    handlers["handandfoot:updated"]?.();
  });
  await act(async () => {
    rejectRemoval(
      new GameApiError("The host removed you from this lobby.", 403, "SEAT_REMOVED"),
    );
  });
  expect(screen.getByText("The host removed you from this lobby.")).toBeTruthy();
  expect(disconnect).toHaveBeenCalledTimes(1);
  expect(getRoom).toHaveBeenCalledTimes(5);
});

it("orders completed books in descending rank order like open piles and inserts newly closed books into rank order", async () => {
  const initial = fixture();
  initial.phase = "play";
  initial.sides[0].opened = true;
  const makeCard = (id: string, rank: string, suit = "hearts") => ({
    id,
    rank,
    suit,
    value: rank === "A" || rank === "2" ? 20 : ["4", "5", "6", "7", "8"].includes(rank) ? 5 : 10,
    wild: rank === "2",
    redThree: false,
  });
  const makeMeld = (id: string, rank: string, complete: boolean, dirty = false) => ({
    id,
    creator: "you",
    kind: "set" as const,
    rank,
    complete,
    dirty,
    bonus: complete ? (dirty ? 300 : 500) : 0,
    cards: Array.from({ length: complete ? 7 : 6 }, (_, index) =>
      makeCard(`${id}-${index}`, rank, dirty && index === 6 ? "spades" : "hearts"),
    ),
  });
  // Intentionally unsorted creation order for both open piles and closed books.
  initial.sides[0].melds = [
    makeMeld("closed-4", "4", true),
    makeMeld("open-5", "5", false),
    makeMeld("closed-q", "Q", true),
    makeMeld("closed-2", "2", true),
    makeMeld("open-a", "A", false),
    makeMeld("closed-9", "9", true),
    makeMeld("open-k", "K", false),
    makeMeld("closed-a", "A", true),
  ];
  initial.hand = [makeCard("hand-k", "K", "clubs"), makeCard("hand-8", "8", "clubs")];

  const afterClose = structuredClone(initial);
  afterClose.revision += 1;
  afterClose.token = "after-close-k";
  afterClose.hand = [makeCard("hand-8", "8", "clubs")];
  const closedK = afterClose.sides[0].melds.find((meld) => meld.id === "open-k")!;
  closedK.cards.push(makeCard("hand-k", "K", "clubs"));
  closedK.complete = true;
  closedK.bonus = 500;

  vi.mocked(getRoom).mockResolvedValue(initial);
  vi.mocked(command).mockResolvedValue(afterClose);
  openRoom();

  const idsIn = (group: HTMLElement) =>
    [...group.querySelectorAll<HTMLElement>(".meld-pile")].map(
      (node) => node.dataset.meldId,
    );

  const closedGroup = await screen.findByRole("group", { name: "Completed books" });
  const openGroup = screen.getByRole("group", { name: "Open piles" });
  expect(idsIn(closedGroup)).toEqual([
    "closed-a",
    "closed-q",
    "closed-9",
    "closed-4",
    "closed-2",
  ]);
  expect(idsIn(openGroup)).toEqual(["open-a", "open-k", "open-5"]);

  // Completing the open K pile inserts it between A and Q in Completed books.
  fireEvent.click(
    within(screen.getByRole("region", { name: "Your private hand" })).getByRole(
      "button",
      { name: "K of clubs" },
    ),
  );
  fireEvent.click(
    within(openGroup).getByRole("button", { name: "Add selected cards to K’s" }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Play draft" }));

  await waitFor(() =>
    expect(idsIn(screen.getByRole("group", { name: "Completed books" }))).toEqual([
      "closed-a",
      "open-k",
      "closed-q",
      "closed-9",
      "closed-4",
      "closed-2",
    ]),
  );
  expect(idsIn(screen.getByRole("group", { name: "Open piles" }))).toEqual([
    "open-a",
    "open-5",
  ]);
});

it("aligns DrawFirstHint tooltips so neither Discard pile nor Stage meld clips off-screen", async () => {
  const pending = fixture();
  pending.phase = "play";
  pending.pickupDrawPending = true;
  vi.mocked(getRoom).mockResolvedValue(pending);
  openRoom();

  const discardControl = await screen.findByRole("group", {
    name: "Discard pile",
  });
  const stageControl = screen.getByRole("group", { name: "Stage meld" });
  const discardActionControl = screen.getByRole("group", { name: "Discard" });

  const discardTooltip = discardControl.querySelector<HTMLElement>(
    ".draw-first-tooltip",
  );
  const stageTooltip = stageControl.querySelector<HTMLElement>(
    ".draw-first-tooltip",
  );
  const discardActionTooltip = discardActionControl.querySelector<HTMLElement>(
    ".draw-first-tooltip",
  );

  expect(discardTooltip?.dataset.align).toBe("start");
  expect(discardTooltip?.dataset.placement).toBe("below");
  expect(stageTooltip?.dataset.align).toBe("start");
  expect(stageTooltip?.dataset.placement).toBe("above");
  expect(discardActionTooltip?.dataset.align).toBe("end");
  expect(discardActionTooltip?.dataset.placement).toBe("above");
});

it("does not trap Tab focus for spectators during scoring when no scoring dialog is open", async () => {
  const spectatingScoring = fixture();
  spectatingScoring.spectating = true;
  spectatingScoring.viewerId = "";
  spectatingScoring.phase = "scoring";
  spectatingScoring.scoring = {
    team: 0,
    debt: 50,
    debtBreakdown: [],
    revision: 1,
    reason: "Poppy went out.",
    remaining: 50,
    canceled: [],
    usedPiles: [],
    broken: [],
    confirmed: false,
    confirmedSides: [],
    redThreeQualified: false,
    options: [],
    score: {
      team: 0,
      cards: 0,
      debt: 50,
      redThrees: 0,
      redCredit: 0,
      books: 0,
      goingOut: 0,
      total: -50,
      canceled: [],
      lostBooks: 0,
      broken: [],
      uncovered: 50,
    },
  };
  vi.mocked(getRoom).mockResolvedValue(spectatingScoring);
  openRoom();

  await screen.findByText(/Watching · Players are settling the round/);
  const cheatSheet = document.querySelector<HTMLElement>(
    '.scoring-cheat-sheet-panel[role="dialog"]',
  );
  expect(cheatSheet?.getAttribute("aria-hidden")).toBe("true");

  const roundButton = screen.getByRole("button", {
    name: /Round \d+\. View round record/,
  });
  roundButton.focus();
  const tab = new KeyboardEvent("keydown", {
    key: "Tab",
    bubbles: true,
    cancelable: true,
  });
  document.dispatchEvent(tab);
  expect(tab.defaultPrevented).toBe(false);
  expect(document.activeElement).toBe(roundButton);
});
