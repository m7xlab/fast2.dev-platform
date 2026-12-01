/**
 * F2DQ theme-aware chart colours.
 *
 * Control-plane tokens in ``globals.css`` are hex / rgba literals
 * (e.g. ``--primary: #3F7C5A``), not HSL component triples. Wrapping
 * them in ``hsl(var(--primary))`` is invalid CSS and yields transparent
 * / wrong colours — the same bug that made sticky-nav see-through.
 *
 * Values are read via ``getComputedStyle`` at access time so a theme
 * flip (``data-theme`` on ``<html>``) is picked up on the next chart
 * render without a module reload.
 */
const root = (): CSSStyleDeclaration => getComputedStyle(document.documentElement);

const cssVar = (name: string): string => {
  const v = root().getPropertyValue(name).trim();
  return v;
};

export const colors = {
  /** Primary accent — ``--primary``. */
  get primary(): string {
    return cssVar('--primary');
  },
  /** Anomaly / fail series — ``--destructive``. */
  get secondary(): string {
    return cssVar('--destructive');
  },
  /** Metric line series — ``--chart-line``. */
  get chatLine(): string {
    return cssVar('--chart-line');
  },
  /** Mark-area band fill — ``--chart-markarea`` (rgba). */
  get markArea(): string {
    return cssVar('--chart-markarea');
  },
  get foreground(): string {
    return cssVar('--foreground');
  },
  get mutedForeground(): string {
    return cssVar('--muted-foreground');
  },
  get border(): string {
    return cssVar('--border');
  },
  get card(): string {
    return cssVar('--card');
  },
  get background(): string {
    return cssVar('--background');
  },
};

export default colors;
