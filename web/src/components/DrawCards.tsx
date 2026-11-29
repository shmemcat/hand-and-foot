import {
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type RefObject,
} from "react";
import { Card } from "./Card";
import {
  DRAW_FLIGHT_MS,
  DRAW_FLIP_MS,
  DRAW_STAGGER_MS,
  RED_REPLACEMENT_MS,
  type DrawRequest,
} from "../hooks/useDrawMotion";
import type { Card as Face } from "../types";

function handStripBounds(strip: HTMLElement | null) {
  if (!strip) return null;
  const bounds = strip.getBoundingClientRect();
  const scale = strip.offsetWidth ? bounds.width / strip.offsetWidth : 1;
  const contentLeft = bounds.left + strip.clientLeft * scale;
  const left = Math.max(0, contentLeft);
  const right = Math.min(
    window.innerWidth,
    contentLeft + strip.clientWidth * scale,
  );
  return right > left ? { left, right, scale } : null;
}

export function DrawCards({
  request,
  cards,
  board,
  toDivider = false,
  toHandDrawer = false,
}: {
  request: DrawRequest;
  cards: Face[];
  board: RefObject<HTMLDivElement | null>;
  toDivider?: boolean;
  toHandDrawer?: boolean;
}) {
  const layer = useRef<HTMLDivElement>(null);
  const [origin, setOrigin] = useState({ left: 0, top: 0 });
  const [clip, setClip] = useState<{ left: number; right: number } | null>(
    null,
  );
  const [targets, setTargets] = useState<
    {
      x: number;
      y: number;
      sx: number;
      sy: number;
      tucked?: "left" | "right";
    }[]
  >([]);
  const ids = cards.map((card) => card.id).join(",");
  const travel = DRAW_FLIGHT_MS;
  const flip = DRAW_FLIP_MS;
  const revealed = useRef<number | null>(null);
  const plannedScroll = useRef<{
    key: number;
    start: number;
    target: number;
    last: number;
  } | null>(null);
  useLayoutEffect(() => {
    if (
      toDivider ||
      toHandDrawer ||
      !cards.length ||
      revealed.current === request.key
    )
      return;
    const strip = board.current?.querySelector<HTMLElement>(".hand-scroll");
    const stripBounds = handStripBounds(strip ?? null);
    if (!strip || !stripBounds) return;
    const slots = [
      ...strip.querySelectorAll<HTMLElement>(".hand-card[data-card-id]"),
    ];
    // The rendered hand is sorted from high to low, independently of draw order.
    const incoming = slots
      .filter((slot) => cards.some((card) => card.id === slot.dataset.cardId))
      .map((slot) => slot.getBoundingClientRect());
    if (incoming.length !== cards.length) return;
    revealed.current = request.key;
    plannedScroll.current = null;
    const { left, right, scale } = stripBounds;
    const higher = incoming[0];
    const inset = 16 * scale;
    const groupLeft = Math.min(...incoming.map((rect) => rect.left));
    const groupRight = Math.max(...incoming.map((rect) => rect.right));
    const fits = groupRight - groupLeft <= right - left - 2 * inset;
    const allFullyVisible = incoming.every(
      (rect) => rect.left >= left && rect.right <= right,
    );
    const anyVisible = incoming.some(
      (rect) => rect.right > left && rect.left < right,
    );
    // Reveal the full drawn group whenever it fits and any card is clipped or
    // off-screen; if the group is too wide to fit together, keep a visible
    // view or otherwise favor the higher card.
    if (fits ? allFullyVisible : anyVisible) return;
    const start = fits ? groupLeft : higher.left;
    const end = fits ? groupRight : higher.right;
    const shift = start < left ? start - left - inset : end - right + inset;
    const nextScroll = strip.scrollLeft + shift / scale;
    const maxScroll = Math.max(0, strip.scrollWidth - strip.clientWidth);
    const predictedTarget =
      strip.scrollWidth > strip.clientWidth
        ? Math.max(0, Math.min(maxScroll, nextScroll))
        : nextScroll;
    plannedScroll.current = {
      key: request.key,
      start: strip.scrollLeft,
      target: predictedTarget,
      last: strip.scrollLeft,
    };
    strip.scrollTo({
      left: nextScroll,
      behavior: "smooth",
    });
  }, [request.key, ids, board, toDivider, toHandDrawer]);
  useLayoutEffect(() => {
    if (toHandDrawer) return;
    const shifts: Animation[] = [];
    for (const slot of board.current?.querySelectorAll<HTMLElement>(
      ".hand-card[data-card-id]",
    ) ?? []) {
      const previous = request.handPositions.get(slot.dataset.cardId!);
      if (!previous || typeof slot.animate !== "function") continue;
      const now = slot.getBoundingClientRect();
      const scale = slot.offsetWidth ? now.width / slot.offsetWidth : 1;
      const x = (previous.left - now.left) / scale;
      const y = (previous.top - now.top) / scale;
      if (!x && !y) continue;
      shifts.push(
        slot.animate(
          [
            { transform: `translate(${x}px, ${y}px)` },
            { transform: "translate(0, 0)" },
          ],
          {
            duration: travel / request.speed,
            easing: "cubic-bezier(.22,.68,.26,1)",
          },
        ),
      );
    }
    return () => shifts.forEach((animation) => animation.cancel());
  }, [request.key, ids, board, toHandDrawer]);
  useLayoutEffect(() => {
    const measure = () => {
      const bounds = layer.current?.getBoundingClientRect();
      setOrigin({ left: bounds?.left ?? 0, top: bounds?.top ?? 0 });
      if (toHandDrawer) {
        setClip(null);
        const drawer = board.current
          ?.querySelector(".hand-drawer-toggle")
          ?.getBoundingClientRect();
        if (!drawer) return;
        setTargets(
          cards.map((_, index) => ({
            x:
              drawer.left +
              drawer.width / 2 -
              request.from.width / 2 -
              request.from.left +
              (index - (cards.length - 1) / 2) * (request.from.width + 6),
            y: drawer.top + 5 - request.from.top,
            sx: 1,
            sy: 1,
          })),
        );
        return;
      }
      if (toDivider) {
        setClip(null);
        const divider = board.current
          ?.querySelector(".game-header")
          ?.getBoundingClientRect().bottom;
        setTargets(
          cards.map(() => ({
            x: 0,
            y:
              (divider ?? request.from.top) -
              request.from.top -
              request.from.height * 0.15,
            sx: 1,
            sy: 1,
          })),
        );
        return;
      }
      const strip = board.current?.querySelector<HTMLElement>(".hand-scroll");
      const stripBounds = handStripBounds(strip ?? null);
      let remainingScroll = 0;
      if (strip && stripBounds && plannedScroll.current?.key === request.key) {
        const planned = plannedScroll.current;
        const currentScroll = strip.scrollLeft;
        const direction = Math.sign(planned.target - planned.start);
        const reversed =
          direction !== 0 &&
          (currentScroll - planned.last) * direction < -1;
        const reached = Math.abs(planned.target - currentScroll) <= 1;
        if (reversed || reached) {
          plannedScroll.current = null;
        } else {
          planned.last = currentScroll;
          remainingScroll =
            (planned.target - currentScroll) * stripBounds.scale;
        }
      }
      if (
        bounds &&
        bounds.width > 0 &&
        stripBounds &&
        bounds.right > stripBounds.left &&
        bounds.left < stripBounds.right
      ) {
        const layerScale = layer.current?.offsetWidth
          ? bounds.width / layer.current.offsetWidth
          : 1;
        setClip({
          left: Math.max(0, (stripBounds.left - bounds.left) / layerScale),
          right: Math.max(0, (bounds.right - stripBounds.right) / layerScale),
        });
      } else {
        setClip(null);
      }
      const slots = [
        ...(board.current?.querySelectorAll<HTMLElement>(
          ".hand-card[data-card-id]",
        ) ?? []),
      ];
      setTargets(
        cards.map((card) => {
          const rect = slots
            .find((slot) => slot.dataset.cardId === card.id)
            ?.getBoundingClientRect();
          if (!rect) return { x: 0, y: 0, sx: 1, sy: 1 };
          const restingLeft = rect.left - remainingScroll;
          const restingRight = restingLeft + rect.width;
          let targetLeft = restingLeft;
          let tucked: "left" | "right" | undefined;
          if (stripBounds) {
            if (restingLeft >= stripBounds.right) {
              targetLeft = stripBounds.right - rect.width * 0.42;
              tucked = "right";
            } else if (restingRight <= stripBounds.left) {
              targetLeft = stripBounds.left - rect.width * 0.58;
              tucked = "left";
            }
          }
          return {
            x: targetLeft - request.from.left,
            y: rect.top - request.from.top,
            sx: rect.width / (request.from.width || 1),
            sy: rect.height / (request.from.height || 1),
            tucked,
          };
        }),
      );
    };
    measure();
    const drawer = toHandDrawer
      ? board.current?.querySelector(".mobile-hand-drawer")
      : null;
    const observer =
      drawer && typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(measure)
        : null;
    if (drawer) observer?.observe(drawer);
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", measure, true);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", measure);
      window.removeEventListener("scroll", measure, true);
    };
  }, [request.key, ids, board, toDivider, toHandDrawer]);
  const divider =
    toDivider && targets[0]
      ? Math.max(
          0,
          targets[0].y + request.from.top + request.from.height * 0.15,
        )
      : undefined;
  return (
    <div
      ref={layer}
      className="draw-flight-layer"
      data-to-divider={toDivider}
      style={
        divider !== undefined
          ? { height: divider - origin.top, bottom: "auto", overflow: "hidden" }
          : clip
            ? { clipPath: `inset(0px ${clip.right}px 0px ${clip.left}px)` }
            : undefined
      }
      aria-hidden="true"
    >
      {request.replaced?.map(({ card, from, to }) => (
        <div
          className="red-replacement-flight"
          key={`replace-${card.id}`}
          style={
            {
              left: from.left - origin.left,
              top: from.top - origin.top,
              width: from.width,
              height: from.height,
              "--replace-x": `${to.left - from.left}px`,
              "--replace-y": `${to.top - from.top}px`,
              "--replace-scale-x": to.width / from.width,
              "--replace-scale-y": to.height / from.height,
              animationDuration: `${RED_REPLACEMENT_MS / request.speed}ms`,
            } as CSSProperties
          }
        >
          <Card card={card} />
        </div>
      ))}
      {cards.map(
        (card, i) =>
          targets[i] && (
            <div
              className="draw-card-flight"
              data-to-divider={toDivider}
              data-to-hand-drawer={toHandDrawer}
              data-tucked={targets[i].tucked}
              key={card.id}
              style={
                {
                  left: request.from.left - origin.left,
                  top: request.from.top - origin.top,
                  width: request.from.width,
                  height: request.from.height,
                  "--draw-x": `${targets[i].x}px`,
                  "--draw-y": `${targets[i].y}px`,
                  "--draw-scale-x": targets[i].sx,
                  "--draw-scale-y": targets[i].sy,
                  "--draw-duration": `${travel / request.speed}ms`,
                  "--draw-flip-duration": `${flip / request.speed}ms`,
                  "--draw-delay": `${((request.replaced?.length ? RED_REPLACEMENT_MS : 0) + i * DRAW_STAGGER_MS) / request.speed}ms`,
                  "--draw-flip-delay": `${((request.replaced?.length ? RED_REPLACEMENT_MS : 0) + 24 + i * DRAW_STAGGER_MS) / request.speed}ms`,
                } as CSSProperties
              }
            >
              {toDivider ? (
                <Card small />
              ) : (
                <div className="draw-card-flip">
                  <div className="draw-card-back">
                    <Card small />
                  </div>
                  <div className="draw-card-face">
                    <Card card={card} small />
                  </div>
                </div>
              )}
            </div>
          ),
      )}
    </div>
  );
}
