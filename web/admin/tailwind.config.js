/** @type {import('tailwindcss').Config} */
const themed = (name) => `rgb(var(--${name}) / <alpha-value>)`;
const statusPalette = (name) => Object.fromEntries(
  [100, 200, 300, 400, 500, 700, 800, 900, 950].map((shade) => [shade, themed(`${name}-${shade}`)])
);

export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        console: {
          ...Object.fromEntries([950, 900, 850, 800, 750, 700, 600, 500, 400, 300, 200, 100, 50]
            .map((shade) => [shade, themed(`console-${shade}`)])),
        },
        accent: {
          DEFAULT: themed('accent'),
          hover: themed('accent-hover'),
          muted: 'rgb(var(--accent) / 0.12)',
          border: 'rgb(var(--accent) / 0.35)',
        },
        'content-strong': themed('content-strong'),
        amber: statusPalette('amber'),
        emerald: statusPalette('emerald'),
        rose: statusPalette('rose'),
        sky: statusPalette('sky'),
      },
      fontFamily: {
        sans: [
          "-apple-system",
          "BlinkMacSystemFont",
          "'Segoe UI'",
          "Roboto",
          "'PingFang SC'",
          "'Hiragino Sans GB'",
          "'Microsoft YaHei'",
          "sans-serif"
        ],
        mono: [
          "'SF Mono'",
          "Consolas",
          "'Liberation Mono'",
          "Menlo",
          "Courier",
          "monospace"
        ]
      }
    },
  },
  plugins: [],
}
