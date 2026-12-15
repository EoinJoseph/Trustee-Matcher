import type { Config } from "tailwindcss";

// Trustee Matcher design system (3 Nov 2026). Source of truth is the
// "Trustee Matcher" design system artifact; these values mirror its
// tokens.json. The original `tu-*` names are kept and remapped so every
// existing screen picks up the new palette; new names cover the rest.
//
// Yellow is a highlighter, not paint: primary buttons, top match scores,
// the active tab marker and the logo. Never yellow text on light grounds.

const config: Config = {
  content: [
    "./app/**/*.{js,ts,jsx,tsx,mdx}",
    "./components/**/*.{js,ts,jsx,tsx,mdx}",
    "./lib/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        tu: {
          yellow: "#FECF05",      // brand (sampled from the logo)
          yellowDark: "#E8BC00",  // brand-strong: hover / pressed
          ink: "#111110",         // text, headings
          slate: "#5C5B55",       // ink-muted: secondary text
          subtle: "#6F6E67",      // ink-subtle: timestamps, placeholders
          mist: "#F7F7F4",        // canvas: page ground
          sunken: "#EFEFEA",      // wells inside cards
          line: "#E3E2DC",        // hairlines
          lineStrong: "#8C8B83",  // input / secondary button borders (3:1)
          wash: "#FFF6CC",        // brand-wash
          onWash: "#4A3B00",      // text on brand-wash
          night: "#111110",       // app bar
          onNight: "#F4F3EE",
          onNightMuted: "#A8A79F",
          cream: "#FFF6CC",       // legacy alias → brand-wash
          success: "#1E6B45",
          successWash: "#E3F3EA",
          warning: "#8A4B00",
          warningWash: "#FDEFD9",
          danger: "#B42318",
          dangerWash: "#FDE8E6",
          focus: "#1F5FAD",
        },
      },
      // Standard scales retuned so legacy `red-*`, `amber-*` etc. classes
      // land on the design system's semantic colours and warm neutrals.
      red: {
        50: "#FDF2F1", 100: "#FDE8E6", 200: "#F6C9C4", 300: "#EEA59D",
        500: "#D0453A", 600: "#B42318", 700: "#B42318", 800: "#921C13", 900: "#6E150E", 950: "#4A0E09",
      },
      amber: {
        50: "#FEF7EC", 100: "#FDEFD9", 200: "#F6D9AE", 300: "#EDBF7A",
        500: "#C27A12", 600: "#A15C00", 700: "#8A4B00", 800: "#723E00", 900: "#5C3200", 950: "#3D2100",
      },
      green: {
        50: "#F0F8F3", 100: "#E3F3EA", 200: "#BFE3CD", 300: "#93CEAB",
        500: "#2E8A5B", 600: "#257A50", 700: "#1E6B45", 800: "#185838", 900: "#12452C",
      },
      blue: {
        50: "#EEF4FB", 100: "#DCE8F7", 200: "#B7D0EE", 300: "#8DB4E3",
        500: "#2F6FBF", 600: "#1F5FAD", 700: "#1A5196", 800: "#15437C", 900: "#103563",
      },
      gray: {
        50: "#F7F7F4", 100: "#EFEFEA", 200: "#E3E2DC", 300: "#C9C8BF", 400: "#8C8B83",
        500: "#6F6E67", 600: "#5C5B55", 700: "#45443F", 800: "#2B2B28", 900: "#111110",
      },
      fontFamily: {
        sans: ["var(--font-sans)", "Helvetica Neue", "Arial", "sans-serif"],
        display: ["var(--font-display)", "Helvetica Neue", "Arial", "sans-serif"],
        mono: ["var(--font-mono)", "ui-monospace", "SF Mono", "Menlo", "monospace"],
      },
      borderRadius: {
        card: "16px",
      },
      boxShadow: {
        raised: "0 1px 2px rgba(17,17,16,0.06), 0 1px 1px rgba(17,17,16,0.04)",
        overlay: "0 16px 40px rgba(17,17,16,0.16), 0 2px 6px rgba(17,17,16,0.08)",
        lift: "0 8px 24px rgba(17,17,16,0.08), 0 1px 2px rgba(17,17,16,0.06)",
      },
      keyframes: {
        "fade-up": {
          from: { opacity: "0", transform: "translateY(6px)" },
          to: { opacity: "1", transform: "translateY(0)" },
        },
        "bar-slide": {
          from: { transform: "translateX(-100%)" },
          to: { transform: "translateX(250%)" },
        },
        "slide-in": {
          from: { transform: "translateX(24px)", opacity: "0" },
          to: { transform: "translateX(0)", opacity: "1" },
        },
        "fade-in": {
          from: { opacity: "0" },
          to: { opacity: "1" },
        },
        "score-pop": {
          "0%": { transform: "scale(0.85)", opacity: "0" },
          "60%": { transform: "scale(1.04)", opacity: "1" },
          "100%": { transform: "scale(1)" },
        },
      },
      animation: {
        "fade-up": "fade-up 220ms cubic-bezier(0.2, 0.7, 0.2, 1) both",
        "bar-slide": "bar-slide 1.4s ease-in-out infinite",
        "score-pop": "score-pop 320ms cubic-bezier(0.2, 0.7, 0.2, 1) both",
      },
    },
  },
  plugins: [],
};

export default config;
