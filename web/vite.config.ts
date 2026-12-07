import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vitest/config';

// The dashboard is a static single-page app: `vite build` writes web/build/,
// which the Python API (api/app.py) serves on the same origin as /api/*.
export default defineConfig({
	plugins: [
		sveltekit({
			adapter: adapter({ pages: 'build', assets: 'build', fallback: '200.html' })
		})
	],
	server: {
		// `pnpm dev`: forward API calls to the Python API on its default port.
		proxy: { '/api': 'http://127.0.0.1:8766' }
	},
	test: {
		include: ['src/**/*.test.ts'],
		environment: 'node'
	}
});
