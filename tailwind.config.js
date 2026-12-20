const v = (name) => `rgb(var(--${name}) / <alpha-value>)`;

module.exports = {
  content: ["./server/templates/**/*.html", "./web/**/*.html", "./web/demo/mock-api.js", "./web/snow.js"],
  darkMode: "media",
  theme: {
    extend: {
      colors: {
        bg: v("bg"),
        grouped: v("grouped"),
        card: v("card"),
        card2: v("card2"),
        ink: v("ink"),
        "ink-2": v("ink2"),
        "ink-3": v("ink3"),
        inverse: v("inverse"),
        accent: v("accent"),
        green: v("green"),
        red: v("red"),
        orange: v("orange"),
        blue: v("blue"),
        yellow: v("yellow"),
        purple: v("purple"),
        sep: "var(--sep)",
        fill: "var(--fill)",
        "fill-2": "var(--fill2)",
      },
      borderColor: {
        DEFAULT: "var(--sep)",
      },
      fontFamily: {
        sans: ["-apple-system", "BlinkMacSystemFont", "SF Pro Text", "SF Pro Display", "Helvetica Neue", "Helvetica", "Arial", "sans-serif"],
        mono: ["SF Mono", "ui-monospace", "Menlo", "Monaco", "Consolas", "monospace"],
      },
      borderRadius: {
        card: "14px",
      },
    },
  },
  plugins: [],
};
