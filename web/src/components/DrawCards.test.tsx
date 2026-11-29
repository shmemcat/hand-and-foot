import { useRef } from "react";
import { render } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { DrawCards } from "./DrawCards";
import type { DrawRequest } from "../hooks/useDrawMotion";
import type { Card } from "../types";

const cards: Card[] = [0, 1].map((i) => ({
  id: `draw-${i}`,
  rank: i === 0 ? "A" : "4",
  suit: "hearts",
  value: i === 0 ? 20 : 5,
  wild: false,
  redThree: false,
}));
const request: DrawRequest = {
  key: 1,
  code: "DRAW",
  round: 1,
  viewer: "you",
  handIds: new Set(),
  handPositions: new Map(),
  speed: 1,
  count: 2,
  afterPickup: false,
  from: { left: 300, top: 100, width: 62, height: 87 },
};
function Hand({
  divider = false,
  drawing = true,
}: {
  divider?: boolean;
  drawing?: boolean;
}) {
  const board = useRef<HTMLDivElement>(null);
  return (
    <div ref={board}>
      <div className="hand-scroll">
        {cards.map((card) => (
          <div className="hand-card" data-card-id={card.id} key={card.id} />
        ))}
      </div>
      {drawing && (
        <DrawCards
          board={board}
          request={request}
          cards={[...cards].reverse()}
          toDivider={divider}
        />
      )}
    </div>
  );
}
function draw(divider = false) {
  const view = render(<Hand drawing={false} />);
  view.rerender(<Hand divider={divider} />);
  return view;
}
function geometry(positions: number[], scale = 1) {
  const scroll = vi.fn();
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
    function (this: Element) {
      if (this.matches(".draw-flight-layer"))
        return new DOMRect(0, 0, 1000 * scale, 800 * scale);
      if (this.matches(".hand-scroll"))
        return new DOMRect(100, 600, 400 * scale, 100 * scale);
      const i = cards.findIndex(
        (card) => card.id === (this as HTMLElement).dataset.cardId,
      );
      return new DOMRect(positions[i] ?? 0, 600, 62 * scale, 87 * scale);
    },
  );
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(
    function (this: HTMLElement) {
      return this.matches(".draw-flight-layer") ? 1000 : 400;
    },
  );
  vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(400);
  Object.defineProperty(HTMLElement.prototype, "scrollTo", {
    configurable: true,
    value: scroll,
  });
  return scroll;
}

it.each([
  ["right", [600, 680], 258],
  ["peeking right", [490, 600], 178],
  ["left", [-100, 20], -216],
  ["peeking left", [60, 160], -56],
  ["opposite edges", [-100, 600], -216],
] as const)(
  "reveals both draws with an inset when they fit, otherwise favors the higher card (%s)",
  (_, positions, expected) => {
    const scroll = geometry([...positions]);
    const view = draw();
    expect(scroll).toHaveBeenCalledExactlyOnceWith({
      left: expected,
      behavior: "smooth",
    });
    view.rerender(<Hand />);
    expect(scroll).toHaveBeenCalledOnce();
  },
);

it.each([
  [200, 600],
  [600, 200],
  [40, 600],
  [200, 300],
])(
  "keeps the hand still when all draws are in view or the group is too wide with one visible (%s, %s)",
  (a, b) => {
    const scroll = geometry([a, b]);
    draw();
    expect(scroll).not.toHaveBeenCalled();
  },
);

it("clips the flight layer to the hand strip and tucks off-screen cards into the matching edge", () => {
  geometry([200, 600]);
  const view = draw();
  const layer = view.container.querySelector<HTMLElement>(".draw-flight-layer")!;
  expect(layer.style.clipPath).toBe("inset(0px 500px 0px 100px)");
  // DrawCards receives cards reversed: index 0 is draw-1 (x=600), index 1 is draw-0 (x=200).
  const flights = [
    ...view.container.querySelectorAll<HTMLElement>(".draw-card-flight"),
  ];
  expect(flights[0].dataset.tucked).toBe("right");
  expect(parseFloat(flights[0].style.getPropertyValue("--draw-x"))).toBeCloseTo(
    500 - 62 * 0.42 - 300,
  );
  expect(flights[1].dataset.tucked).toBeUndefined();
  expect(parseFloat(flights[1].style.getPropertyValue("--draw-x"))).toBeCloseTo(
    200 - 300,
  );
});

it("keeps a partially visible card untucked while tucking a fully off-screen partner", () => {
  geometry([40, 600]);
  const view = draw();
  const flights = [
    ...view.container.querySelectorAll<HTMLElement>(".draw-card-flight"),
  ];
  expect(flights[0].dataset.tucked).toBe("right");
  expect(flights[1].dataset.tucked).toBeUndefined();
  expect(parseFloat(flights[1].style.getPropertyValue("--draw-x"))).toBeCloseTo(
    40 - 300,
  );
});

it("tucks fully off-left cards into the left edge of the hand strip", () => {
  geometry([-100, 300]);
  const view = draw();
  const flights = [
    ...view.container.querySelectorAll<HTMLElement>(".draw-card-flight"),
  ];
  expect(flights[0].dataset.tucked).toBeUndefined();
  expect(flights[1].dataset.tucked).toBe("left");
  expect(parseFloat(flights[1].style.getPropertyValue("--draw-x"))).toBeCloseTo(
    100 - 62 * 0.58 - 300,
  );
});

it("aims auto-scrolled cards at their post-scroll resting positions from frame zero", () => {
  geometry([600, 680]);
  const view = draw();
  const flights = [
    ...view.container.querySelectorAll<HTMLElement>(".draw-card-flight"),
  ];
  expect(flights[0].dataset.tucked).toBeUndefined();
  expect(flights[1].dataset.tucked).toBeUndefined();
  expect(parseFloat(flights[0].style.getPropertyValue("--draw-x"))).toBeCloseTo(
    680 - 258 - 300,
  );
  expect(parseFloat(flights[1].style.getPropertyValue("--draw-x"))).toBeCloseTo(
    600 - 258 - 300,
  );
});

it("accounts for CSS zoom when revealing off-screen cards", () => {
  const scroll = geometry([500, 580], 0.8);
  draw();
  expect(scroll).toHaveBeenCalledExactlyOnceWith({
    left: expect.closeTo(278),
    behavior: "smooth",
  });
});

it("does not move or horizontally clip the private hand for another player's draw", () => {
  const scroll = geometry([600, 680]);
  const view = draw(true);
  expect(scroll).not.toHaveBeenCalled();
  const layer = view.container.querySelector<HTMLElement>(".draw-flight-layer")!;
  expect(layer.style.clipPath).toBe("");
});
