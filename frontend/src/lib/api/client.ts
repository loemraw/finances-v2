import createClient from 'openapi-fetch';
import { formatWhen } from '$lib/format';
import type { components, paths } from './schema';

export const api = createClient<paths>({ baseUrl: '' });

export type Schemas = components['schemas'];

/** A response from the backend that refused the request, with its reason as the message. */
export class ApiError extends Error {
	readonly status: number;

	constructor(message: string, status: number) {
		super(message);
		this.name = 'ApiError';
		this.status = status;
	}
}

const UNREACHABLE = "Couldn't reach the app. Check that it's running, then try again.";

/** Whether a proxy answered because the backend couldn't, rather than the backend itself. */
function isUnreachable(error: unknown, detail: unknown, status: number): boolean {
	const isEmpty = error === undefined || (typeof error === 'string' && error.trim() === '');
	return (status >= 500 && isEmpty) || (status >= 502 && status <= 504 && !detail);
}

/** Seconds aren't shown, and it wouldn't work yet at the minute that it's in. */
function nextMinute(moment: string): string {
	return new Date(Math.ceil(Date.parse(moment) / 60_000) * 60_000).toISOString();
}

/** The reason in an error body: a string, or for validation errors a list of `{ msg }`. */
function describeError(error: unknown, status: number): string {
	const detail =
		typeof error === 'object' && error !== null && 'detail' in error ? error.detail : undefined;
	if (isUnreachable(error, detail, status)) {
		return UNREACHABLE;
	}
	if (typeof detail === 'string' && detail) {
		const again = 'again' in Object(error) ? (error as { again: string }).again : null;
		return again ? `${detail} It works again ${formatWhen(nextMinute(again))}.` : detail;
	}
	if (Array.isArray(detail)) {
		const messages = detail
			.map((item: unknown) =>
				typeof item === 'object' && item !== null && 'msg' in item ? String(item.msg) : ''
			)
			.map((message) => message.replace(/^Value error, /, ''))
			.filter(Boolean);
		if (messages.length > 0) {
			return messages.join('; ');
		}
	}
	return `Something went wrong in the app (error ${status}). Try again. If it happens again, the app's log says why.`;
}

export async function unwrap<T>(
	promise: Promise<{ data?: T; error?: unknown; response: Response }>
): Promise<T> {
	let result: { data?: T; error?: unknown; response: Response };
	try {
		result = await promise;
	} catch (cause) {
		throw new Error(UNREACHABLE, { cause });
	}
	const { data, error, response } = result;
	// A 204 has no body, so its missing data is not a failure.
	if (error !== undefined || !response.ok || (data === undefined && response.status !== 204)) {
		throw new ApiError(describeError(error, response.status), response.status);
	}
	return data as T;
}

/** Whether no answer came, so nobody knows if a save was made. */
export function isUnanswered(err: unknown): boolean {
	return !(err instanceof ApiError) || err.message === UNREACHABLE;
}

/** What to tell people about a failed request. */
export function reasonFor(err: unknown): string {
	return err instanceof Error ? err.message : String(err);
}
