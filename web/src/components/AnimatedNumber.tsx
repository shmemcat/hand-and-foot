import { useEffect, useRef, useState } from "react";
import { reducedMotionPreference } from "../lib/motionPreference";

export function AnimatedNumber({
  value,
  from = value,
}: {
  value: number;
  from?: number;
}) {
  const [shown, setShown] = useState(from);
  const current = useRef(from);
  useEffect(() => {
    if (reducedMotionPreference().matches) {
      current.current = value;
      setShown(value);
      return;
    }
    const start = performance.now();
    const from = current.current;
    let frame = 0;
    function count(time: number) {
      const progress = Math.max(0, Math.min(1, (time - start) / 460));
      const next = Math.round(
        from + (value - from) * (1 - (1 - progress) ** 3),
      );
      current.current = next;
      setShown(next);
      if (progress < 1) frame = requestAnimationFrame(count);
    }
    frame = requestAnimationFrame(count);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return (
    <>
      <span aria-hidden="true">{shown.toLocaleString()}</span>
      <span className="sr-only">{value.toLocaleString()}</span>
    </>
  );
}
