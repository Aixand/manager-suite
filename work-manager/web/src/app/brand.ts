import { createBrand } from "../bbb/foundations/brands";
import type { ThemeTokens } from "../bbb/foundations/brands";
import { aixandPalette } from "./palette";

const sans = "'Onest Variable', system-ui, -apple-system, 'Segoe UI', sans-serif";
const heading = `'Parkinsans Variable', ${sans}`;

/**
 * Gives the BBB color roles their Aixand values, as aixand-suite does. Roles that only exist in this
 * newer BBB (the sidebar frame, field edges, segmented controls) are derived from the same palette.
 */
function colorTokens(palette: typeof aixandPalette.light): ThemeTokens {
  const ink = (share: number) => `color-mix(in srgb, ${palette.text} ${share}%, ${palette.surface})`;
  return {
    "--bbb-brand-ink": palette.text,
    "--bbb-brand-accent": palette.teal,
    "--bbb-brand-support": palette.secondary,
    "--bbb-brand-tint": palette.muted,
    "--bbb-brand-paper": palette.muted,
    "--bbb-color-canvas": palette.canvas,
    "--bbb-color-surface": palette.surface,
    "--bbb-color-surface-muted": palette.muted,
    "--bbb-color-surface-inset": palette.inset,
    "--bbb-color-surface-glass": palette.glass,
    "--bbb-color-thumb": palette.surface,
    "--bbb-color-skeleton": palette.fieldHover,
    "--bbb-color-text": ink(90),
    "--bbb-color-text-secondary": ink(66),
    "--bbb-color-text-muted": ink(66),
    "--bbb-color-border": palette.border,
    "--bbb-color-border-strong": palette.borderStrong,
    "--bbb-color-field-surface": palette.muted,
    "--bbb-color-field-hover-surface": palette.fieldHover,
    "--bbb-color-field-hover-border": palette.borderStrong,
    "--bbb-color-field-outline": `color-mix(in srgb, ${palette.borderStrong} 45%, ${palette.surface})`,
    "--bbb-color-field-outline-hover": palette.borderStrong,
    "--bbb-color-accent-hover": palette.actionHover,
    "--bbb-color-accent-pressed": palette.actionPressed,
    "--bbb-color-accent-text": palette.actionText,
    "--bbb-color-accent-subtle": palette.muted,
    "--bbb-color-accent-subtle-hover": palette.fieldHover,
    "--bbb-color-on-accent": palette.onAction,
    "--bbb-color-supporting-hover": palette.text,
    "--bbb-color-supporting-pressed": palette.text,
    "--bbb-color-supporting-subtle": palette.muted,
    "--bbb-color-supporting-subtle-hover": palette.fieldHover,
    "--bbb-color-sidebar-hover": palette.fieldHover,
    "--bbb-content-sidebar-accent-text": palette.actionText,
    "--bbb-color-scrim": palette.scrim,
  };
}

/** In dark mode the suite softens text and status colors on its content pages. */
const darkTokens: ThemeTokens = {
  // The frame stays darker than the cards but apart from the page, and its current item stands out.
  "--bbb-brand-paper": aixandPalette.dark.inset,
  "--bbb-color-thumb": aixandPalette.dark.border,
  "--bbb-color-sidebar-raised": aixandPalette.dark.muted,
  "--bbb-color-sidebar-text": `color-mix(in srgb, ${aixandPalette.dark.text} 90%, ${aixandPalette.dark.surface})`,
  "--bbb-color-sidebar-text-secondary": aixandPalette.dark.secondary,
  "--bbb-color-sidebar-text-muted": aixandPalette.dark.secondary,
  "--bbb-content-heading": "#BFBFBF",
  "--bbb-color-text": "#B4B4B4",
  "--bbb-color-text-secondary": "#A4A4A4",
  "--bbb-color-text-muted": "#929292",
  "--bbb-color-accent-text": "#79B4B6",
  "--bbb-color-accent-subtle": "#293436",
  "--bbb-color-supporting-hover": "#BFBFBF",
  "--bbb-color-supporting-pressed": "#BFBFBF",
  "--bbb-color-success": "#87B89A",
  "--bbb-color-warning": "#C6AB76",
  "--bbb-color-danger": "#D48C94",
  "--bbb-color-danger-hover": "#E1A4AA",
  "--bbb-color-danger-pressed": "#EDB8BE",
  "--bbb-color-danger-text": "#D48C94",
  "--bbb-color-field-hover-border": "#55585C",
};

/** The Aixand colors on BBB's own shapes, with the variable fonts this app bundles. */
export const workManagerBrand = createBrand({
  id: "work-manager",
  name: "Work Manager",
  logo: { type: "wordmark", text: "work", suffix: ".", label: "Work Manager" },
  tokens: {
    "--bbb-font-sans": sans,
    "--bbb-font-heading": heading,
    "--bbb-font-wordmark": heading,
    "--bbb-font-mono": "'Martian Mono Variable', ui-monospace, SFMono-Regular, Consolas, monospace",
  },
  modes: {
    light: colorTokens(aixandPalette.light),
    dark: { ...colorTokens(aixandPalette.dark), ...darkTokens },
  },
});
