import * as React from "react";
import { cn } from "@/lib/utils";
import { useBrandLogo } from "@/lib/branding";
import { useUi } from "@/stores/ui";

/**
 * fast2.dev brand mark.
 *
 * Inline SVG (no asset round-trip) so it inherits `currentColor` and stays
 * crisp at every size. Geometry follows the brandbook:
 *   - isometric cubic blocks arranged into a forward chevron
 *   - top faces lit with Orange Highlight, mid with Orange Mid,
 *     accent cubes with Red Accent, depth facets with Deep Shadow
 *   - rim highlight along the chevron's top edge
 *
 * Two visual modes:
 *   <Logo />          → full colour (default)
 *   <Logo mono />     → monochrome, uses currentColor
 */
interface LogoProps extends React.SVGAttributes<SVGSVGElement> {
  size?: number;
  mono?: boolean;
  title?: string;
}

export const Logo = React.forwardRef<SVGSVGElement, LogoProps>(
  ({ size = 32, mono = false, title = "fast2.dev", className, ...rest }, ref) => {
    const accent = mono ? "currentColor" : "#C92125"; // Red Accent
    const highlight = mono ? "currentColor" : "#F8832F"; // Orange Highlight
    const mid = mono ? "currentColor" : "#D85F18"; // Orange Mid
    const shadow = mono ? "currentColor" : "#3F1402"; // Deep Shadow
    const rim = mono ? "currentColor" : "#FFEACC"; // Rim Highlight
    return (
      <svg
        ref={ref}
        width={size}
        height={size}
        viewBox="0 0 64 64"
        role="img"
        aria-label={title}
        xmlns="http://www.w3.org/2000/svg"
        className={className}
        style={{ display: "inline-block", verticalAlign: "middle", ...rest.style }}
        {...rest}
      >
        {title ? <title>{title}</title> : null}
        {/* Cube 1 — bottom-left of cluster (Deep Shadow) */}
        <g>
          <polygon points="6,40 18,46 30,40 18,34" fill={mid} />
          <polygon points="6,40 6,52 18,58 18,46" fill={shadow} />
          <polygon points="30,40 30,52 18,58 18,46" fill={shadow} opacity="0.85" />
          <polygon points="6,40 18,34 30,40 18,46" fill={mid} opacity="0.95" />
        </g>
        {/* Cube 2 — middle-left (Red Accent) */}
        <g>
          <polygon points="14,28 26,34 38,28 26,22" fill={accent} />
          <polygon points="14,28 14,40 26,46 26,34" fill={accent} opacity="0.8" />
          <polygon points="38,28 38,40 26,46 26,34" fill={accent} opacity="0.65" />
          <polygon points="14,28 26,22 38,28 26,34" fill={highlight} />
        </g>
        {/* Cube 3 — middle-right (Orange Highlight, chevron's top-front) */}
        <g>
          <polygon points="26,22 38,28 50,22 38,16" fill={highlight} />
          <polygon points="26,22 26,34 38,40 38,28" fill={mid} />
          <polygon points="50,22 50,34 38,40 38,28" fill={shadow} opacity="0.7" />
          <polygon points="26,22 38,16 50,22 38,28" fill={rim} opacity="0.4" />
        </g>
        {/* Cube 4 — tip of the chevron (Red Accent, brightest) */}
        <g>
          <polygon points="38,16 50,22 56,19 50,16" fill={rim} />
          <polygon points="38,16 38,28 50,22 50,10" fill={highlight} />
          <polygon points="50,22 56,19 56,12 50,10" fill={accent} />
        </g>
        {/* Rim highlight stripe along the chevron top */}
        <polyline
          points="14,28 26,22 38,16 50,10"
          fill="none"
          stroke={rim}
          strokeOpacity="0.65"
          strokeWidth="1.2"
          strokeLinejoin="round"
          strokeLinecap="round"
        />
      </svg>
    );
  },
);
Logo.displayName = "Logo";

/**
 * `fast2.dev` wordmark in Share Tech Mono (geometric, all-lowercase).
 *
 * Renders the brand string with the `.dev` in the warm accent (Orange Mid
 * by default). Used everywhere a lockup appears — sidebar header, login hero.
 */
interface WordmarkProps {
  size?: number;
  mono?: boolean;
  className?: string;
}

export function Wordmark({ size = 18, mono = false, className }: WordmarkProps) {
  return (
    <span
      className={className}
      style={{
        fontFamily: '"Share Tech Mono", ui-monospace, SFMono-Regular, monospace',
        fontSize: `${size}px`,
        lineHeight: 1,
        letterSpacing: "0.02em",
        color: mono ? "currentColor" : "var(--foreground, #1C1C1A)",
      }}
    >
      fast2<span style={{ color: mono ? "currentColor" : "#D85F18" }}>.dev</span>
    </span>
  );
}

/**
 * Combined lockup — icon + wordmark side by side. Used in the sidebar and
 * login hero.
 */
export function Lockup({
  size = 32,
  textSize = 18,
  mono = false,
}: {
  size?: number;
  textSize?: number;
  mono?: boolean;
}) {
  return (
    <span className="inline-flex items-center gap-2">
      <Logo size={size} mono={mono} />
      <Wordmark size={textSize} mono={mono} />
    </span>
  );
}

/**
 * Horizontal brand lockup — used in the sidebar top.
 *
 * Official assets from ``brand-catalog/logo``
 * (logo-horizontal-*-bg.png, 1161×297). Follows the SPA effective theme
 * so Light/Dark/System all pick the right wordmark. Collapsed sidebar
 * falls back to the square favicon so the 68px rail still fits.
 *
 * A custom logo from Admin → Appearance (``/api/branding``) replaces both
 * the lockup and the collapsed favicon; the same image is used for light
 * and dark themes, scaled down to fit the header.
 */
interface HorizontalLockupProps {
  /** Pixel height of the lockup (or the favicon when iconOnly). */
  size?: number;
  /** When true (default false), hide the wordmark so only the icon is shown. */
  iconOnly?: boolean;
  className?: string;
  alt?: string;
}

const HORIZONTAL_ASPECT = 1161 / 297;

export function HorizontalLockup({
  size = 28,
  iconOnly = false,
  className,
  alt = "fast2.dev",
}: HorizontalLockupProps) {
  const effectiveTheme = useUi((s) => s.effectiveTheme);
  const custom = useBrandLogo("horizontal");

  if (!custom.ready) {
    return (
      <span
        aria-hidden
        className={cn("inline-block shrink-0", className)}
        style={{
          height: size,
          width: iconOnly ? size : Math.round(size * HORIZONTAL_ASPECT),
        }}
      />
    );
  }

  if (custom.url) {
    return (
      <img
        src={custom.url}
        alt="Company logo"
        className={cn("shrink-0 object-contain", className)}
        style={{
          maxWidth: iconOnly ? 40 : 216,
          maxHeight: 40,
          width: "auto",
          height: "auto",
        }}
      />
    );
  }

  if (iconOnly) {
    return (
      <img
        src="/favicon.png"
        alt={alt}
        width={size}
        height={size}
        className={cn("shrink-0", className)}
      />
    );
  }

  const src =
    effectiveTheme === "dark"
      ? "/logo-horizontal-dark-bg.png"
      : "/logo-horizontal-light-bg.png";

  return (
    <img
      src={src}
      alt={alt}
      height={size}
      width={Math.round(size * HORIZONTAL_ASPECT)}
      className={cn("shrink-0", className)}
      style={{ height: size, width: "auto" }}
    />
  );
}

/**
 * Vertical brand lockup — uses the official PNG assets from ``brand-catalog/logo``
 * (logo-vertical-*). Height is fixed
 * and width follows the PNG so mixed exports (1161×968 light, 1025×868
 * dark) stay undistorted. Use this for splash/login pages. A custom
 * vertical logo from Admin → Appearance replaces every variant.
 */
interface VerticalLockupProps {
  height?: number;
  /** Background tone — selects the matching PNG variant. */
  bg?: "black" | "white" | "auto";
  className?: string;
  alt?: string;
}

export function VerticalLockup({
  height = 96,
  bg = "auto",
  className,
  alt = "fast2.dev",
}: VerticalLockupProps) {
  const style = { height, width: "auto" } as const;
  const custom = useBrandLogo("vertical");

  if (!custom.ready) {
    return <span aria-hidden className={cn("inline-block", className)} style={{ height }} />;
  }
  if (custom.url) {
    return (
      <img
        src={custom.url}
        alt="Company logo"
        className={cn("object-contain", className)}
        style={style}
      />
    );
  }
  if (bg === "black") {
    return (
      <img
        src="/logo-vertical-black-bg.png"
        alt={alt}
        className={className}
        style={style}
      />
    );
  }
  if (bg === "white") {
    return (
      <img
        src="/logo-vertical-white-bg.png"
        alt={alt}
        className={className}
        style={style}
      />
    );
  }
  return (
    <picture>
      <source
        srcSet="/logo-vertical-dark.png"
        media="(prefers-color-scheme: dark)"
      />
      <img
        src="/logo-vertical-light.png"
        alt={alt}
        className={className}
        style={style}
      />
    </picture>
  );
}
