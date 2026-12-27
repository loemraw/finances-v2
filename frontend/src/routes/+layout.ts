import type { LayoutLoad } from './$types';
import { loadAlerts } from './banks/alerts';

export const ssr = false;

/** Loaded with each page, so that an alert is there from the start and moves nothing. */
export const load: LayoutLoad = async ({ fetch, url }) => ({
	// Banks says it at the bank itself.
	alerts: url.pathname === '/banks' ? [] : await loadAlerts(fetch)
});
