import { api, unwrap, type Schemas } from '$lib/api/client';
import type { Fetch } from '$lib/books/book';

export type Alert = Schemas['AlertOut'];

/** What's wrong with the banks. None if that isn't known, because the page itself says why then. */
export async function loadAlerts(fetch?: Fetch): Promise<Alert[]> {
	try {
		return (await unwrap(api.GET('/api/alerts', { fetch }))).alerts;
	} catch {
		return [];
	}
}
