import { defineConfig, loadEnv } from 'vite';

export default defineConfig(({ command, mode }) => {
  if (command !== 'build') return {};
  const env = loadEnv(mode, process.cwd(), 'VITE_');
  const allowed = ['VITE_API_URL', 'VITE_TILE_URL', 'VITE_TILE_CREDIT'];
  if (Object.keys(env).some(key => !allowed.includes(key) && env[key])) {
    throw new Error('Unexpected client environment variable');
  }
  const tiles = env.VITE_TILE_URL;
  if (tiles) {
    const url = new URL(tiles);
    if (!tiles.startsWith('https://') || url.username || url.password || url.search || url.hash ||
        /(^|\.)localhost\.?$|^127\.|^\[::1\]$|^0\.0\.0\.0$/i.test(url.hostname) ||
        !['{z}', '{x}', '{y}'].every(key => tiles.includes(key)) ||
        !env.VITE_TILE_CREDIT?.trim() || /[<>]/.test(env.VITE_TILE_CREDIT)) {
      throw new Error('Expected public HTTPS XYZ tiles and plain text attribution');
    }
  }
  let api = env.VITE_API_URL || '/';
  // A developer's local .env must never point a release at the visitor's PC.
  if (/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?\/?$/i.test(api)) api = '/';
  if (api !== '/') {
    const url = new URL(api);
    if (url.protocol !== 'https:' || url.username || url.password || url.search ||
        url.hash || !api.startsWith('https://') ||
        /(^|\.)localhost\.?$|^127\.|^\[::1\]$|^0\.0\.0\.0$/i.test(url.hostname)) {
      throw new Error('VITE_API_URL must be / or a public HTTPS URL');
    }
  }
  return { define: { 'import.meta.env.VITE_API_URL': JSON.stringify(api) } };
});
