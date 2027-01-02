import fs from "node:fs";
import path from "node:path";
import { expect, it } from "vitest";

const srcDir = path.resolve(__dirname, "..");
const readCss = (relPath: string) =>
  fs.readFileSync(path.join(srcDir, relPath), "utf8");

function hexToRgb(hex: string): [number, number, number] {
  const clean = hex.replace(/^#/, "");
  return [
    parseInt(clean.slice(0, 2), 16),
    parseInt(clean.slice(2, 4), 16),
    parseInt(clean.slice(4, 6), 16),
  ];
}

function relativeLuminance([r, g, b]: [number, number, number]): number {
  const [R, G, B] = [r, g, b].map((channel) => {
    const s = channel / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * R + 0.7152 * G + 0.0722 * B;
}

function contrastRatio(
  fg: [number, number, number],
  bg: [number, number, number],
): number {
  const [light, dark] = [relativeLuminance(fg), relativeLuminance(bg)].sort(
    (a, b) => b - a,
  );
  return (light + 0.05) / (dark + 0.05);
}

function readToken(css: string, blockSelector: string, token: string): string {
  const blockIndex = css.indexOf(blockSelector);
  expect(blockIndex).toBeGreaterThanOrEqual(0);
  const open = css.indexOf("{", blockIndex);
  const close = css.indexOf("}", open);
  const block = css.slice(open, close);
  const match = new RegExp(`${token}:\\s*([^;]+);`).exec(block);
  expect(match, `Missing ${token} in ${blockSelector}`).toBeTruthy();
  return match![1].trim();
}

function clamp(lo: number, val: number, hi: number): number {
  return Math.max(lo, Math.min(hi, val));
}

function parseClampDvh(css: string, varName: string) {
  const re = new RegExp(
    `${varName}:\\s*clamp\\(\\s*([0-9.]+)px,\\s*calc\\(\\s*([-0-9.]+)px\\s*\\+\\s*([0-9.]+)dvh\\s*\\),\\s*([0-9.]+)px\\s*\\)`,
  );
  const match = re.exec(css);
  expect(match, `Expected clamp() formula for ${varName}`).toBeTruthy();
  const [, lo, offset, slope, hi] = match!.map(Number);
  return (height: number) => clamp(lo, offset + (slope * height) / 100, hi);
}

it("keeps short mobile front pages scrollable instead of clipping Rules/About (#741-1)", () => {
  const css = readCss("sister-site.css");
  const mediaStart = css.indexOf(
    "@media (max-height: 660px) and (max-width: 768px)",
  );
  expect(mediaStart).toBeGreaterThan(0);
  const homeRuleStart = css.indexOf(".site-frame.site-home", mediaStart);
  const homeRuleEnd = css.indexOf("}", homeRuleStart);
  const homeRule = css.slice(homeRuleStart, homeRuleEnd);

  expect(homeRule).not.toMatch(/\boverflow:\s*clip\b/);
  expect(homeRule).toContain("min-height: 100dvh;");
  expect(homeRule).toContain("height: auto;");
  expect(homeRule).toContain("overflow-y: auto;");
});

it("defines viewport-safe alignment and downward placement for DrawFirstHint tooltips (#741-4)", () => {
  const boardCss = readCss("game-board.css");
  const mobileCss = readCss("mobile-game.css");

  expect(boardCss).toMatch(
    /\.draw-first-tooltip\[data-align="start"\]\s*\{[^}]*left:\s*0;[^}]*right:\s*auto;/s,
  );
  expect(boardCss).toMatch(
    /\.draw-first-tooltip\[data-placement="below"\]\s*\{[^}]*top:\s*calc\(100%\s*\+\s*10px\);[^}]*bottom:\s*auto;/s,
  );
  expect(boardCss).toContain(
    ".game-header:has(.draw-first-tooltip:not([hidden]))",
  );
  expect(mobileCss).toContain(
    '.mobile-game .game-header .draw-first-tooltip[data-placement="below"]',
  );
});

it("prevents narrow-desktop header turn-message overlap and seat overflow (#741-5)", () => {
  const boardCss = readCss("game-board.css");

  expect(boardCss).toMatch(
    /\.desktop-player-navigation\s*>\s*\.player-board-nav\s*\{[^}]*justify-content:\s*safe center;[^}]*overflow-x:\s*auto;/s,
  );
  expect(boardCss).toMatch(
    /\.desktop-player-navigation\s+\.board-player\s*\{[^}]*flex:\s*0 0 auto;/s,
  );
  const narrowStart = boardCss.indexOf(
    "@media (min-width: 769px) and (max-width: 1024px)",
  );
  expect(narrowStart).toBeGreaterThan(0);
  const narrowBlock = boardCss.slice(narrowStart);
  expect(narrowBlock).toContain('"hint"');
  expect(narrowBlock).toContain("grid-area: hint;");
});

it("only reserves mobile hand-drawer bottom margin when .mobile-hand-drawer is mounted (#741-6)", () => {
  const mobileCss = readCss("mobile-game.css");
  const mainStart = mobileCss.indexOf(
    ".site-frame.table-frame:has(.mobile-game, .opening-board) > main",
  );
  const mainEnd = mobileCss.indexOf("}", mainStart);
  const mainBlock = mobileCss.slice(mainStart, mainEnd);

  expect(mainBlock).not.toContain("margin-bottom");
  expect(mobileCss).toMatch(
    /\.site-frame\.table-frame:has\(\.mobile-hand-drawer\)\s*>\s*main\s*\{[^}]*margin-bottom:\s*var\(--hand-drawer-height,\s*184px\);/s,
  );
});

it("meets WCAG AA (>= 4.5:1) contrast on SettingsGear dropdown hover in both light and dark modes (#741-8)", () => {
  const stylesCss = readCss("styles.css");
  const gearCss = readCss("components/SettingsGear.module.css");

  const hoverRule = /\.menuItem:hover[^{]*\{([^}]*)\}/.exec(gearCss);
  expect(hoverRule).toBeTruthy();
  expect(hoverRule![1]).toContain("color: var(--button-text);");
  expect(hoverRule![1]).toContain("background-color: var(--primary);");

  const lightBg = readToken(stylesCss, ":root {", "--primary");
  const lightFg = readToken(stylesCss, ":root {", "--button-text");
  const darkBlock = stylesCss.slice(
    stylesCss.indexOf(':root[data-theme="dark"]'),
    stylesCss.indexOf("}", stylesCss.indexOf(':root[data-theme="dark"]')),
  );
  const darkBg = darkBlock.includes("--primary:")
    ? readToken(stylesCss, ':root[data-theme="dark"]', "--primary")
    : lightBg;
  const darkFg = darkBlock.includes("--button-text:")
    ? readToken(stylesCss, ':root[data-theme="dark"]', "--button-text")
    : lightFg;

  expect(contrastRatio(hexToRgb(lightFg), hexToRgb(lightBg))).toBeGreaterThanOrEqual(
    4.5,
  );
  expect(contrastRatio(hexToRgb(darkFg), hexToRgb(darkBg))).toBeGreaterThanOrEqual(
    4.5,
  );
});

it("keeps 5- and 6-card open meld .meld-count unclipped on compact desktop heights 620px-990px (#741-10)", () => {
  const boardCss = readCss("game-board.css");
  const compactStart = boardCss.indexOf(
    "@media (min-width: 769px) and (max-height: 990px)",
  );
  expect(compactStart).toBeGreaterThan(0);
  const compactBlock = boardCss.slice(compactStart);

  const frameMy = parseClampDvh(compactBlock, "--hf-frame-my");
  const framePt = parseClampDvh(compactBlock, "--hf-frame-pt");
  const framePb = parseClampDvh(compactBlock, "--hf-frame-pb");
  const navMb = parseClampDvh(compactBlock, "--hf-nav-mb");
  const headerH = parseClampDvh(compactBlock, "--hf-header-height");
  const browserH = parseClampDvh(compactBlock, "--table-browser-height");
  const handH = parseClampDvh(compactBlock, "--table-hand-height");
  const closedCardH = parseClampDvh(compactBlock, "--hf-closed-card-h");
  const meldCardH = parseClampDvh(compactBlock, "--meld-card-h");
  const meldStep = parseClampDvh(compactBlock, "--meld-layer-step");
  const meldsGap = parseClampDvh(compactBlock, "--hf-melds-gap");

  const closedExtraMatch =
    /--hf-closed-row-h:\s*calc\(\s*var\(--hf-closed-card-h\)\s*\+\s*clamp\(\s*([0-9.]+)px,\s*calc\(\s*([-0-9.]+)px\s*\+\s*([0-9.]+)dvh\s*\),\s*([0-9.]+)px\s*\)\s*\)/.exec(
      compactBlock,
    );
  expect(closedExtraMatch).toBeTruthy();
  const [, cLo, cOff, cSlope, cHi] = closedExtraMatch!.map(Number);

  for (let height = 620; height <= 990; height += 5) {
    const dvh = height / 100;
    const chrome =
      frameMy(height) * 2 +
      framePt(height) +
      framePb(height) +
      navMb(height) +
      56;
    const pilesH = clamp(
      246,
      height - chrome - headerH(height) - browserH(height) - handH(height),
      420,
    );
    const closedRowH =
      closedCardH(height) + clamp(cLo, cOff + cSlope * dvh, cHi);
    const meldsPt = clamp(2, -4 + 1 * dvh, 8);
    const openAvail = pilesH - meldsPt - closedRowH - meldsGap(height);

    const kindFs = clamp(9.5, 7 + 0.4 * dvh, 11);
    const kindMb = clamp(2, -2 + 0.7 * dvh, 6);
    const countMt = clamp(3, -3 + 1 * dvh, 8);
    const countFs = clamp(10, 6 + 0.65 * dvh, 12);
    const fiveOrSixCardOpenHeight =
      kindFs * 1.25 +
      kindMb +
      meldCardH(height) +
      4 * meldStep(height) +
      countMt +
      countFs * 1.4;

    // Leave at least 8px slack for a horizontal scrollbar so .meld-count never clips.
    expect(
      openAvail - fiveOrSixCardOpenHeight,
      `Height ${height}px clipped open meld count`,
    ).toBeGreaterThanOrEqual(8);
  }
});

it("uses WCAG AA readable --secondary-text in light mode across game, round record, and account CSS (#741-11)", () => {
  const stylesCss = readCss("styles.css");
  const secondaryText = readToken(stylesCss, ":root {", "--secondary-text");
  const panel = readToken(stylesCss, ":root {", "--panel");
  const surface = readToken(stylesCss, ":root {", "--surface");
  const emblem = readToken(stylesCss, ":root {", "--emblem");

  expect(
    contrastRatio(hexToRgb(secondaryText), hexToRgb(panel)),
  ).toBeGreaterThanOrEqual(4.5);
  expect(
    contrastRatio(hexToRgb(secondaryText), hexToRgb(surface)),
  ).toBeGreaterThanOrEqual(4.5);

  // Also verify negative .round-record-score pill contrast (14% emblem mixed over surface).
  const surfaceRgb = hexToRgb(surface);
  const emblemRgb = hexToRgb(emblem);
  const pillBg: [number, number, number] = [
    Math.round(surfaceRgb[0] * 0.86 + emblemRgb[0] * 0.14),
    Math.round(surfaceRgb[1] * 0.86 + emblemRgb[1] * 0.14),
    Math.round(surfaceRgb[2] * 0.86 + emblemRgb[2] * 0.14),
  ];
  expect(
    contrastRatio(hexToRgb(secondaryText), pillBg),
  ).toBeGreaterThanOrEqual(4.5);

  // Dark theme keeps --secondary-text mapped to --secondary.
  expect(
    readToken(stylesCss, ':root[data-theme="dark"]', "--secondary-text"),
  ).toBe("var(--secondary)");

  const boardCss = readCss("game-board.css");
  const recordCss = readCss("round-record.css");
  const accountCss = readCss("account.css");

  expect(boardCss).toMatch(
    /\.board-player\[data-leading="true"\]\s+\.board-player-score\s*\{[^}]*color:\s*var\(--secondary-text\);/s,
  );
  expect(boardCss).toMatch(/\.meld-kind\s*\{[^}]*color:\s*var\(--secondary-text\);/s);
  expect(boardCss).toMatch(
    /\.meld-staged-count\s*\{[^}]*color:\s*var\(--secondary-text\);/s,
  );
  expect(recordCss).toMatch(
    /\.round-record-eyebrow\s*\{[^}]*color:\s*var\(--secondary-text\);/s,
  );
  expect(recordCss).toMatch(
    /\.round-record-score\[data-negative="true"\]\s*\{[^}]*color:\s*var\(--secondary-text\);/s,
  );
  expect(accountCss).toMatch(
    /\.profile-verification\.not-verified\s*\{[^}]*color:\s*var\(--secondary-text\);/s,
  );
});

it("scopes the 5-row .opening-board > .game-page desktop grid to min-width: 769px so mobile opening has no empty grid void (#750-2)", () => {
  const openingCss = readCss("opening-sequence.css");
  const desktopMediaStart = openingCss.indexOf("@media (min-width: 769px) {");
  expect(desktopMediaStart).toBeGreaterThanOrEqual(0);

  // Find the matching closing brace for the @media (min-width: 769px) block.
  let depth = 0;
  let desktopMediaEnd = -1;
  for (let i = openingCss.indexOf("{", desktopMediaStart); i < openingCss.length; i++) {
    if (openingCss[i] === "{") depth += 1;
    else if (openingCss[i] === "}") {
      depth -= 1;
      if (depth === 0) {
        desktopMediaEnd = i;
        break;
      }
    }
  }
  expect(desktopMediaEnd).toBeGreaterThan(desktopMediaStart);

  const desktopBlock = openingCss.slice(desktopMediaStart, desktopMediaEnd + 1);
  const outsideDesktop =
    openingCss.slice(0, desktopMediaStart) +
    openingCss.slice(desktopMediaEnd + 1);

  expect(desktopBlock).toContain(".opening-board > .game-page {");
  expect(desktopBlock).toContain(".game-page.round-opened > .board-carousel");
  expect(desktopBlock).toContain(".game-page.round-opened > .hand-dock");

  expect(outsideDesktop).not.toContain(".opening-board > .game-page");
  expect(outsideDesktop).not.toContain(
    ".game-page.round-opened > .hand-dock",
  );
});

it("opens mobile expanded-drawer .foot-preview downward above hand cards without clipping or -50% shift (#750-3)", () => {
  const mobileCss = readCss("mobile-game.css");
  const mediaStart = mobileCss.indexOf("@media (max-width: 768px) {");
  expect(mediaStart).toBeGreaterThanOrEqual(0);

  let depth = 0;
  let mediaEnd = -1;
  for (let i = mobileCss.indexOf("{", mediaStart); i < mobileCss.length; i++) {
    if (mobileCss[i] === "{") depth += 1;
    else if (mobileCss[i] === "}") {
      depth -= 1;
      if (depth === 0) {
        mediaEnd = i;
        break;
      }
    }
  }
  expect(mediaEnd).toBeGreaterThan(mediaStart);
  const mobileBlock = mobileCss.slice(mediaStart, mediaEnd + 1);

  const baseRule = /\.mobile-hand-drawer\s+\.foot-preview\s*\{([^}]*)\}/.exec(
    mobileBlock,
  );
  expect(baseRule).toBeTruthy();
  expect(baseRule![1]).toContain("left: auto;");
  expect(baseRule![1]).toContain("right: 0;");
  const zMatch = /z-index:\s*(\d+);/.exec(baseRule![1]);
  expect(zMatch).toBeTruthy();
  expect(Number(zMatch![1])).toBeGreaterThanOrEqual(20);

  const expandedRule =
    /\.mobile-hand-drawer\s+\.hand-heading\s+\.foot-preview\s*\{([^}]*)\}/.exec(
      mobileBlock,
    );
  expect(expandedRule).toBeTruthy();
  expect(expandedRule![1]).toContain("top: calc(100% + 8px);");
  expect(expandedRule![1]).toContain("bottom: auto;");

  const openRule =
    /\.mobile-hand-drawer\s+\.foot-status\[data-preview-open="true"\]\s+\.foot-preview\s*\{([^}]*)\}/.exec(
      mobileBlock,
    );
  expect(openRule).toBeTruthy();
  expect(openRule![1]).toContain("transform: translateY(0);");
});

it("keeps desktop hand dock at fixed height and fits red-three notice inline on the hand-actions row", () => {
  const boardCss = readCss("game-board.css");

  expect(boardCss).not.toMatch(/minmax\(\s*var\(--table-hand-height\),\s*auto\s*\)/);
  expect(boardCss).not.toMatch(/\.game-page\s*>\s*\.hand-dock\s*\{[^}]*height:\s*auto;/s);
  expect(boardCss).toMatch(
    /\.game-page\s+\.hand-actions\s*>\s*\.red-three-actions\s*\{[^}]*flex:\s*1 1 0;[^}]*margin-top:\s*0;[^}]*text-align:\s*center;/s,
  );
  expect(boardCss).toMatch(
    /\.game-page\s*>\s*\.hand-dock\s*>\s*\.inline-error\s*\{[^}]*position:\s*absolute;/s,
  );
});
