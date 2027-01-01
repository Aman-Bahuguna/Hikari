import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';

/**
 * The playground runs the desktop app's renderer from ../apps/desktop/src. The website has its own npm install, and on
 * Vercel the app's node_modules don't exist, so that code's packages come from here.
 */
let root = '';
const appCodeUsesOurPackages: Plugin = {
  name: 'app-code-uses-our-packages',
  enforce: 'pre',
  configResolved(config) {
    root = config.root;
  },
  resolveId(id, importer, options) {
    if (!importer?.includes('/apps/desktop/src/') || !/^@?[a-z]/.test(id)) return null;
    return this.resolve(id, `${root}/src/main.tsx`, { ...options, skipSelf: true });
  },
};

export default defineConfig({
  plugins: [appCodeUsesOurPackages, react()],
  server: { fs: { allow: ['..'] } },
  build: {
    target: 'es2022',
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [{ name: 'three', test: /node_modules[\\/]three[\\/]/ }],
        },
      },
    },
  },
});
