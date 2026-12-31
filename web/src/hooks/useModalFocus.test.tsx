import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useModalFocus } from "./useModalFocus";

function Harness({
  active,
  showVisibleDialog,
  onEscape = vi.fn(),
}: {
  active: boolean;
  showVisibleDialog: boolean;
  onEscape?: () => void;
}) {
  useModalFocus(active, `${active}:${showVisibleDialog}`, onEscape);
  return (
    <div>
      <button type="button">Outside button</button>
      {showVisibleDialog && (
        <div role="dialog" aria-label="Visible modal">
          <button type="button">First modal action</button>
          <button type="button">Second modal action</button>
        </div>
      )}
      <div role="dialog" aria-hidden="true" aria-label="Closed popover">
        <button type="button">Hidden action</button>
      </div>
    </div>
  );
}

it("ignores aria-hidden dialogs instead of trapping Tab focus", () => {
  render(<Harness active={true} showVisibleDialog={false} />);
  const outside = screen.getByRole("button", { name: "Outside button" });
  outside.focus();
  const tab = new KeyboardEvent("keydown", {
    key: "Tab",
    bubbles: true,
    cancelable: true,
  });
  document.dispatchEvent(tab);
  expect(tab.defaultPrevented).toBe(false);
  expect(document.activeElement).toBe(outside);
});

it("still traps focus inside a visible dialog when an aria-hidden dialog follows it in DOM order", () => {
  const onEscape = vi.fn();
  render(
    <Harness active={true} showVisibleDialog={true} onEscape={onEscape} />,
  );
  const first = screen.getByRole("button", { name: "First modal action" });
  const second = screen.getByRole("button", { name: "Second modal action" });
  // jsdom offsetParent is null unless stubbed.
  for (const button of [first, second]) {
    Object.defineProperty(button, "offsetParent", {
      configurable: true,
      value: document.body,
    });
  }
  second.focus();
  fireEvent.keyDown(document, { key: "Tab" });
  expect(document.activeElement).toBe(first);
  fireEvent.keyDown(document, { key: "Escape" });
  expect(onEscape).toHaveBeenCalledOnce();
});
