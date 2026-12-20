// shadcn/ui zinc theme as Tailwind tokens. Every colour is a CSS variable set in input.css (:root for light, .dark for dark), so one class works in both themes. Build with tailwind/build.sh; the output is committed at recorder_glue/static/app.css so the server needs no Node.
const token = (name) => `hsl(var(--${name}) / <alpha-value>)`;
module.exports = {
  content: ["../recorder_glue/templates/**/*.html", "../recorder_glue/static/*.js"],
  darkMode: "class",
  theme: {
    extend: {
      // System fonts: nothing to download before text shows. Inter stays first for people who have it installed.
      fontFamily: { sans: ["Inter", "ui-sans-serif", "system-ui", "-apple-system", '"Segoe UI"', "Roboto", '"Helvetica Neue"', "Arial", "sans-serif"] },
      colors: {
        page: token("page"), border: token("border"), input: token("input"), ring: token("ring"), background: token("background"), foreground: token("foreground"),
        primary: { DEFAULT: token("primary"), foreground: token("primary-foreground") }, secondary: { DEFAULT: token("muted"), foreground: token("accent-foreground") },
        muted: { DEFAULT: token("muted"), foreground: token("muted-foreground") }, accent: { DEFAULT: token("muted"), foreground: token("accent-foreground") },
        destructive: { DEFAULT: token("destructive"), foreground: token("primary-foreground") }, card: { DEFAULT: token("background"), foreground: token("foreground") },
        soft: token("soft"), faint: token("faint"),
        // Status tints (badge and alert background), words on them, and their borders: the Four-Tone Rule's emerald, red and amber in both themes.
        success: { DEFAULT: token("success"), foreground: token("success-foreground") },
        danger: { DEFAULT: token("danger"), foreground: token("danger-foreground"), line: token("danger-line") },
        warn: { DEFAULT: token("warn"), foreground: token("warn-foreground"), line: token("warn-line") },
      },
      borderColor: { DEFAULT: "hsl(var(--border))" },
      ringOffsetColor: { DEFAULT: "hsl(var(--background))" },
      borderRadius: { lg: "0.5rem", md: "calc(0.5rem - 2px)", sm: "calc(0.5rem - 4px)" },
    },
  },
  plugins: [],
};
