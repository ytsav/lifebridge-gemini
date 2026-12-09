/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      fontFamily: {
        serif: ['Newsreader', 'Georgia', 'serif'],
        sans: ['"Plus Jakarta Sans"', 'system-ui', '-apple-system', 'sans-serif'],
        mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
      },
      colors: {
        canvas: '#FAF9F6',
        surface: '#FFFFFF',
        subtle: '#F3F1EC',
        ink: '#141413',
        muted: '#5C5A55',
        faint: '#8A877F',
        line: '#E6E3DC',
        accent: '#0F5C4D',
        'accent-hover': '#0B463B',
        'accent-soft': '#EDF7F4',
        danger: '#A61C1C',
        'danger-soft': '#FDF2F2',
        warn: '#8A5300',
        'warn-soft': '#FEF7E6',
      },
    },
  },
  plugins: [],
}
