// Static build for Netlify (dist/). The build id = UTC build time + git short hash
// (+ "-dirty" when the working tree has uncommitted changes), shown in the HUD
// and written into every exported meta.json (app.version / extensions.t005.build).
import { defineConfig } from 'vite';
import { execSync } from 'node:child_process';
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';

function git(cmd) {
  try {
    return execSync(`git ${cmd}`, { stdio: ['ignore', 'pipe', 'ignore'] }).toString().trim();
  } catch {
    return '';
  }
}

const pkg = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8'));
const now = new Date();
const stamp = now.toISOString().replace(/[-:]/g, '').replace(/\.\d+Z$/, 'Z'); // 20261121T143000Z
const hash = git('rev-parse --short HEAD');
const dirty = git('status --porcelain -- .') ? '-dirty' : '';
const BUILD = {
  id: `${stamp.slice(0, 13)}Z${hash ? `-${hash}${dirty}` : ''}`, // 20261121T1430Z-5c06f72-dirty (UTC)
  time: now.toISOString(),
  git: hash ? `${hash}${dirty}` : 'none',
  version: pkg.version,
};

export default defineConfig({
  base: './',
  define: {
    __BUILD__: JSON.stringify(BUILD),
  },
  build: {
    outDir: 'dist',
    target: 'es2022',
    sourcemap: true,
    chunkSizeWarningLimit: 4000,
  },
  worker: { format: 'es' },
  server: { host: true },
  plugins: [
    {
      name: 'write-build-json',
      closeBundle() {
        mkdirSync('dist', { recursive: true });
        writeFileSync('dist/build.json', JSON.stringify(BUILD, null, 2) + '\n');
      },
    },
  ],
});
