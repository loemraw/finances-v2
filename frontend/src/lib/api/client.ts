import createClient from 'openapi-fetch';
import type { components, paths } from './schema';

export const api = createClient<paths>({ baseUrl: '' });

export type Schemas = components['schemas'];
export type Health = Schemas['HealthOut'];
export type Setting = Schemas['SettingOut'];
export type LedgerCommit = Schemas['LedgerCommitOut'];

export async function unwrap<T>(
	promise: Promise<{ data?: T; error?: unknown; response: Response }>
): Promise<T> {
	const { data, error, response } = await promise;
	if (error !== undefined || data === undefined) {
		const detail =
			typeof error === 'object' && error !== null && 'detail' in error
				? String((error as { detail: unknown }).detail)
				: `Request failed (HTTP ${response.status})`;
		throw new Error(detail);
	}
	return data;
}
