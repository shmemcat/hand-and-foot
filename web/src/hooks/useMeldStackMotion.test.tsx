import { useRef } from "react";
import { render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useMeldStackMotion } from "./useMeldStackMotion";
import { MeldStackCovers } from "../components/MeldStackCovers";
import type { Card as CardData } from "../types";

afterEach(() => {
  vi.restoreAllMocks();
});

function StackHarness({
  cards,
  reduced = false,
}: {
  cards: { id: string; top: string }[];
  reduced?: boolean;
}) {
  const board = useRef<HTMLDivElement>(null);
  useMeldStackMotion(board, "room:1:you:0:false", reduced);
  return (
    <div ref={board}>
      <div className="meld-pile" data-meld-id="meld-k">
        <div className="meld-card-layers">
          {cards.map((card) => (
            <div
              key={card.id}
              className="meld-card-layer"
              data-card-id={card.id}
              style={{ top: card.top }}
            />
          ))}
        </div>
      </div>
    </div>
  );
}

it("animates calc()-positioned meld layers with computed pixel offsets instead of NaNpx", () => {
  const originalGetComputedStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => {
    const base = originalGetComputedStyle(element);
    const rawTop = (element as HTMLElement).style?.top ?? "";
    const match = /^calc\((\d+)\s*\*\s*var\(--meld-layer-step,\s*(\d+)px\)\)$/.exec(
      rawTop,
    );
    if (!match) return base;
    const px = `${Number(match[1]) * Number(match[2])}px`;
    return new Proxy(base, {
      get(target, prop) {
        if (prop === "top") return px;
        const value = Reflect.get(target, prop, target);
        return typeof value === "function" ? value.bind(target) : value;
      },
    });
  });

  const animateCalls: { id: string; frames: Keyframe[] }[] = [];
  const animateMock = vi.fn(function (
    this: HTMLElement,
    frames: Keyframe[] | PropertyIndexedKeyframes | null,
  ) {
    animateCalls.push({
      id: this.dataset.cardId ?? "",
      frames: Array.isArray(frames) ? frames : [],
    });
    return {
      cancel: vi.fn(),
      pause: vi.fn(),
      play: vi.fn(),
      playState: "running",
      onfinish: null,
    } as unknown as Animation;
  });
  Object.defineProperty(HTMLElement.prototype, "animate", {
    configurable: true,
    value: animateMock,
  });

  const view = render(
    <StackHarness
      cards={[
        { id: "k1", top: "calc(0 * var(--meld-layer-step, 25px))" },
        { id: "k2", top: "calc(1 * var(--meld-layer-step, 25px))" },
        { id: "k3", top: "calc(2 * var(--meld-layer-step, 25px))" },
      ]}
    />,
  );
  expect(animateCalls).toHaveLength(0);

  // Insert a wild ahead of the bottom natural card k3 so k3 slides from 50px to 75px.
  view.rerender(
    <StackHarness
      cards={[
        { id: "k1", top: "calc(0 * var(--meld-layer-step, 25px))" },
        { id: "k2", top: "calc(1 * var(--meld-layer-step, 25px))" },
        { id: "wild-2", top: "calc(2 * var(--meld-layer-step, 25px))" },
        { id: "k3", top: "calc(3 * var(--meld-layer-step, 25px))" },
      ]}
    />,
  );

  expect(animateCalls).toEqual([
    {
      id: "k3",
      frames: [{ top: "50px" }, { top: "75px" }],
    },
  ]);
  expect(JSON.stringify(animateCalls)).not.toContain("NaN");
});

it("falls back to offsetTop when computed top is unparsed and never emits NaNpx", () => {
  const animateMock = vi.fn(() => ({
    cancel: vi.fn(),
    pause: vi.fn(),
    play: vi.fn(),
    playState: "running",
    onfinish: null,
  })) as unknown as HTMLElement["animate"];
  Object.defineProperty(HTMLElement.prototype, "animate", {
    configurable: true,
    value: animateMock,
  });

  let bottomOffset = 34;
  const view = render(
    <StackHarness
      cards={[
        { id: "k1", top: "calc(0 * 17px)" },
        { id: "k2", top: "calc(1 * 17px)" },
        { id: "k3", top: "calc(2 * 17px)" },
      ]}
    />,
  );
  const k3 = view.container.querySelector<HTMLElement>(
    '.meld-card-layer[data-card-id="k3"]',
  )!;
  Object.defineProperty(k3, "offsetTop", {
    configurable: true,
    get: () => bottomOffset,
  });

  // Prime prior offsetTop cleanly, then insert wild and bump offsetTop.
  view.rerender(
    <StackHarness
      cards={[
        { id: "k1", top: "calc(0 * 17px)" },
        { id: "k2", top: "calc(1 * 17px)" },
        { id: "k3", top: "calc(2 * 17px)" },
      ]}
    />,
  );
  bottomOffset = 51;
  view.rerender(
    <StackHarness
      cards={[
        { id: "k1", top: "calc(0 * 17px)" },
        { id: "k2", top: "calc(1 * 17px)" },
        { id: "wild-2", top: "calc(2 * 17px)" },
        { id: "k3", top: "calc(3 * 17px)" },
      ]}
    />,
  );

  expect(animateMock).toHaveBeenCalledWith(
    [{ top: "34px" }, { top: "51px" }],
    expect.objectContaining({ easing: "cubic-bezier(0.22, 0.68, 0.26, 1)" }),
  );
});

it("keeps MeldStackCovers cover offsets finite even if animation keyframes are non-numeric", () => {
  const card: CardData = {
    id: "k3",
    rank: "K",
    suit: "hearts",
    value: 10,
    wild: false,
    redThree: false,
  };
  function CoverHarness() {
    const board = useRef<HTMLDivElement>(null);
    return (
      <div ref={board} className="game-page">
        <div className="meld-pile" data-meld-id="meld-k">
          <div className="meld-card-layer" data-card-id="k3" style={{ top: "75px" }}>
            <div className="card" />
          </div>
        </div>
        <MeldStackCovers
          flightKey="k-wild"
          targets={[{ meldId: "meld-k", card }]}
          board={board}
        />
      </div>
    );
  }
  const view = render(<CoverHarness />);
  const cover = view.container.querySelector<HTMLElement>(".meld-stack-cover");
  expect(cover).toBeTruthy();
  expect(cover!.style.getPropertyValue("--cover-from-y")).toBe("0px");
  expect(cover!.style.getPropertyValue("--cover-to-y")).toBe("0px");
});
