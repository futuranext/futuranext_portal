// Tailwind do portal de cotações com a identidade visual da FuturaNext (mesmas cores de platform.css:
// --navy #081a2a, --ink #102838, --green #08ce88, --green-dark #087554, --paper #f3f7f3, --border #d8e3de).
// O CSS é gerado só para esta página (/portal/cotacao-seguros); o restante da FuturaNext usa platform.css.
const brand = {
  50: '#e8f8ef', 100: '#d7f2e4', 200: '#b4e8cf', 300: '#6be6b3', 400: '#2fd99c',
  500: '#08ce88', 600: '#087554', 700: '#065f45', 800: '#064c39', 900: '#053d2e', 950: '#03261d',
}

module.exports = {
  content: [`${__dirname.split('\\').join('/')}/**/*.{ts,tsx}`],
  theme: {
    extend: {
      colors: {
        // Ações principais: verde FuturaNext (600 = --green-dark, contraste AA com texto branco).
        primary: brand,
        // Estados "bot"/"concluído" no mesmo verde da marca.
        green: brand,
        // Neutros da FuturaNext (cinza esverdeado + azul-marinho) no lugar do slate padrão.
        slate: {
          50: '#f3f7f3', 100: '#e9f0ec', 200: '#d8e3de', 300: '#b9cbc3', 400: '#799287',
          500: '#506673', 600: '#3d5361', 700: '#243b4a', 800: '#102838', 900: '#081a2a', 950: '#050f19',
        },
      },
      fontFamily: {
        sans: ['"DM Sans"', 'system-ui', 'sans-serif'],
        display: ['Outfit', '"DM Sans"', 'system-ui', 'sans-serif'],
      },
    },
  },
  plugins: [],
}
