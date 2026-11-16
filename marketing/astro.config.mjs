// @ts-check
import react from '@astrojs/react';
import sitemap from '@astrojs/sitemap';
import tailwind from '@tailwindcss/vite';
import { defineConfig } from 'astro/config';

/**
 * The marketing site: static pages, one interactive island (the signup wizard).
 *
 * Astro, not another SPA, because this is the page a stranger loads on a Kenyan
 * mobile network before they trust us with their business. It ships zero JavaScript
 * except where we ask for it, so the hero is readable long before any bundle lands.
 *
 * The API is PROXIED, not called cross-origin. The signup draft lives in an httpOnly
 * cookie (no browser storage — the hard rule of this system), and a same-origin proxy
 * is what lets the browser attach it without CORS credentials, a preflight on every
 * step, and a second copy of the trusted-origins list to keep in sync.
 */
export default defineConfig({
  site: 'https://wifios.co.ke',
  // Every URL ends in a slash — the canonical form the static server redirects to.
  trailingSlash: 'always',
  integrations: [
    react(),
    // sitemap-index.xml + sitemap-0.xml at build time. Utility pages that carry noindex are
    // left out: a sitemap listing a noindex URL is a contradiction Search Console flags.
    sitemap({
      filter: (page) => !/\/(find-console|404)\/?$/.test(page),
      changefreq: 'weekly',
      lastmod: new Date(),
      serialize(item) {
        const path = new URL(item.url).pathname;
        item.priority = path === '/' ? 1.0 : /^\/(pricing|features)\/$/.test(path) ? 0.9 : 0.8;
        if (/^\/(privacy|terms)\/$/.test(path)) item.priority = 0.3;
        return item;
      },
    }),
  ],
  vite: {
    plugins: [tailwind()],
    server: {
      // Dev server only: allow the compose service hostname so the site is reachable at
      // http://marketing:4900 on the docker network. Astro's bundled Vite wants an
      // explicit list here (it ignores `true`).
      allowedHosts: ['marketing', 'localhost', '127.0.0.1'],
      proxy: {
        '/api': {
          target: process.env.API_ORIGIN ?? 'http://localhost:8000',
          changeOrigin: true,
        },
      },
    },
  },
});
