// Tailwind do portal de cotações (mesmo tema do portal Equinos de origem).
// O CSS é gerado só para esta página (/portal/cotacao-seguros); o restante da FuturaNext usa platform.css.
module.exports = {
  content: [`${__dirname.split('\\').join('/')}/**/*.{ts,tsx}`],
  theme: {
    extend: {
      colors: {
        primary: {
          50: '#eff6ff', 100: '#dbeafe', 200: '#bfdbfe', 300: '#93c5fd', 400: '#60a5fa',
          500: '#3b82f6', 600: '#2563eb', 700: '#1d4ed8', 800: '#1e40af', 900: '#1e3a8a',
        },
        equinos: { green: '#16a34a', dark: '#1a1a2e', accent: '#e2e8f0' },
      },
    },
  },
  plugins: [],
}
