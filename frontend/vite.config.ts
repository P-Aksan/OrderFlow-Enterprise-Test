
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],

  // GitHub Pages repository path
  base: '/OrderFlow-Enterprise-Test/',

  server: {
    host: '0.0.0.0',
    port: 5173
  },

  define: {
    'process.env': {}
  }
});
