import { render, waitFor } from "@testing-library/react";
import { expect, it } from "vitest";
import { AchievementIcon } from "./AchievementIcon";
import { Gear, Icon } from "./Icons";
import { ProfileIcon } from "./ProfileIcon";

it("renders Font Awesome SVG icons with visible overflow so overhang is not clipped", async () => {
  const iconView = render(<Icon name="cards" />);
  const cardsSvg = iconView.container.querySelector("svg");
  expect(cardsSvg?.getAttribute("viewBox")).toBe("0 0 512 512");
  expect(cardsSvg?.getAttribute("overflow")).toBe("visible");

  const gearView = render(<Gear />);
  expect(gearView.container.querySelector("svg")?.getAttribute("overflow")).toBe(
    "visible",
  );

  const achievementView = render(<AchievementIcon name="book-open" />);
  expect(
    achievementView.container.querySelector("svg")?.getAttribute("overflow"),
  ).toBe("visible");

  const profileView = render(<ProfileIcon name="cards" />);
  await waitFor(() => {
    const path = profileView.container.querySelector("path");
    expect(path?.getAttribute("d")).toContain("-17.2");
  });
  expect(
    profileView.container.querySelector("svg")?.getAttribute("overflow"),
  ).toBe("visible");

  const { PROFILE_ICONS } = await import("../lib/profileIcons");
  const { profileIcons } = await import("../lib/profileIconData");
  for (const key of ["seal", "unicorn"] as const) {
    expect(PROFILE_ICONS.some((icon) => icon.key === key)).toBe(true);
    expect(profileIcons[key]?.paths.length).toBeGreaterThan(0);
  }
});
