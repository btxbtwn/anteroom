/** Official marketplace logos from Vendoo's symbols-logo set. */

import { useId } from "react";
import { OFFICIAL_LOGOS, hasOfficialLogo, type OfficialLogo } from "./marketplaceLogos";

export { hasOfficialLogo as hasMarketplaceLogo };

export function marketplaceLogoColor(id: string): string {
  const logo = OFFICIAL_LOGOS[id];
  if (!logo) return "#5C6578";
  const solid = logo.paths.map((p) => p.fill).find((f) => f && !f.startsWith("url("));
  return solid || "#5C6578";
}

function GradientDefs({
  logo,
  prefix,
}: {
  logo: OfficialLogo;
  prefix: string;
}) {
  if (!logo.defs?.length) return null;
  return (
    <defs>
      {logo.defs.includes("a") ? (
        <linearGradient id={`${prefix}-a`} x1="17.6%" y1="74.5%" x2="84.8%" y2="20.1%">
          <stop stopColor="#FECB40" offset="0%" />
          <stop stopColor="#F7507C" offset="30.9%" />
          <stop stopColor="#4852E8" offset="63.9%" />
          <stop stopColor="#47CDAE" offset="100%" />
        </linearGradient>
      ) : null}
      {logo.defs.includes("paint0_radial_86_2295") ? (
        <radialGradient
          id={`${prefix}-paint0_radial_86_2295`}
          cx="0"
          cy="0"
          r="1"
          gradientUnits="userSpaceOnUse"
          gradientTransform="matrix(0 22.9085 -23.3737 0 24 23)"
        >
          <stop offset="0.17" stopColor="#273517" />
          <stop offset="0.53" stopColor="#728C55" />
          <stop offset="1" stopColor="#B4CB26" />
        </radialGradient>
      ) : null}
    </defs>
  );
}

function remapFill(fill: string | undefined, prefix: string): string | undefined {
  if (!fill) return undefined;
  const m = /^url\(#(.+)\)$/.exec(fill);
  if (!m) return fill;
  return `url(#${prefix}-${m[1]})`;
}

/**
 * The box a logo is drawn in. "square" fits every logo in size×size. "wordmark"
 * draws a wide wordmark (eBay, Etsy, Depop) at its own proportions with about
 * the same area as the others (1.2 × size²), so a short word is not dwarfed by
 * a long one at row size; square marks keep size×size.
 */
export function marketplaceLogoBox(id: string, size: number, fit: "square" | "wordmark" = "square"): { width: number; height: number } {
  const logo = OFFICIAL_LOGOS[id];
  if (fit === "wordmark" && logo) {
    const [, , w, h] = logo.viewBox.split(/\s+/).map(Number);
    const aspect = w / h;
    if (aspect >= 1.5) {
      const height = Math.round(Math.sqrt((1.2 * size * size) / aspect));
      return { width: Math.round(height * aspect), height };
    }
  }
  return { width: size, height: size };
}

export function MarketplaceLogo({
  id,
  label,
  size = 16,
  fit = "square",
}: {
  id: string;
  label: string;
  size?: number;
  fit?: "square" | "wordmark";
}) {
  const reactId = useId().replace(/:/g, "");
  const prefix = `mpl-${reactId}`;
  const logo = OFFICIAL_LOGOS[id];
  // In a square, eBay draws its Favicon 2.0 shopping bag and Etsy/Depop draw
  // their one-letter marks (the letters on their app icons): their wordmarks
  // squeezed into 14-20px were a few pixels tall or wider than the rail.
  const mark = logo && fit === "square" ? logo.compact : undefined;
  const box = marketplaceLogoBox(id, size, fit === "square" && !mark ? "wordmark" : fit);
  const wide = box.width !== size || box.height !== size;

  const trimmedLabel = label.trim();
  const a11yProps = trimmedLabel
    ? { role: "img" as const, title: trimmedLabel, "aria-label": trimmedLabel }
    : { "aria-hidden": true as const };

  if (logo) {
    const drawn = mark ?? logo;
    return (
      <span
        className="marketplace-logo inline-flex shrink-0 items-center justify-center"
        {...a11yProps}
        style={{ width: wide ? box.width : size, height: size }}
      >
        <svg
          width={wide ? box.width : size - 2}
          height={wide ? box.height : size - 2}
          viewBox={drawn.viewBox}
          preserveAspectRatio="xMidYMid meet"
          aria-hidden="true"
        >
          <GradientDefs logo={logo} prefix={prefix} />
          {drawn.paths.map((path, index) => (
            <path
              key={index}
              d={path.d}
              fill={remapFill(path.fill, prefix)}
              fillRule={path.fillRule}
              clipRule={path.clipRule}
            />
          ))}
        </svg>
      </span>
    );
  }

  const letter = (trimmedLabel || id || "?").trim().charAt(0).toUpperCase() || "?";
  return (
    <span
      className="marketplace-logo marketplace-logo-fallback"
      {...a11yProps}
      style={{ width: size, height: size }}
    >
      <span className="marketplace-logo-letter" aria-hidden="true">
        {letter}
      </span>
    </span>
  );
}
