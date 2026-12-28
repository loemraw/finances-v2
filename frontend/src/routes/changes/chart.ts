import { api, reasonFor, unwrap } from '$lib/api/client';
import { addDays, daysBetween } from '$lib/days';
import type { Dates, Day, Part } from './data';

const MOST_DAYS_PER_REQUEST = 370;
/** A chart can read over 30 years of daily values. A longer report can still be opened. */
export const MOST_CHART_DAYS = 32 * MOST_DAYS_PER_REQUEST;
const FIRST_DATE = '0001-01-02';

/** The day before the first point must fit in the backend's calendar too. */
export function moveWindow(today: string, since: string, width: number): Dates {
	const span = Math.max(1, Math.min(width, daysBetween(FIRST_DATE, today)));
	const latest = addDays(today, -span);
	const from = since > latest ? latest : since < FIRST_DATE ? FIRST_DATE : since;
	return { since: from, until: addDays(from, span) };
}

export async function loadDays(
	{ since, until }: Dates,
	of: string | null,
	signal: AbortSignal
): Promise<Part<Day[]>> {
	const count = daysBetween(since, until) + 1;
	if (count > MOST_CHART_DAYS) {
		return { reason: 'There are too many days to draw. Zoom in or choose a shorter period.' };
	}
	if (since < FIRST_DATE) {
		return { reason: 'The chart needs a day before the first date. Choose a later start.' };
	}
	try {
		const days: Day[] = [];
		// The service limits each request and reads from the same books for all of them.
		for (let offset = 0; offset < count; offset += MOST_DAYS_PER_REQUEST) {
			signal.throwIfAborted();
			const query = {
				to: addDays(until, -offset),
				days: Math.min(MOST_DAYS_PER_REQUEST, count - offset),
				account: of ?? undefined
			};
			days.push(
				...(await unwrap(api.GET('/api/changes/days', { params: { query }, signal }))).days
			);
		}
		return { value: days };
	} catch (error) {
		return { reason: reasonFor(error) };
	}
}

/** Compare the precise values. Floats are only used for positions on the screen. */
export function compareAmounts(a: string, b: string): number {
	const negative = a.startsWith('-');
	if (negative !== b.startsWith('-')) {
		return negative ? -1 : 1;
	}
	const [wholeA = '', fractionA = ''] = (negative ? a.slice(1) : a).split('.');
	const [wholeB = '', fractionB = ''] = (negative ? b.slice(1) : b).split('.');
	const order = wholeA.length - wholeB.length || wholeA.localeCompare(wholeB);
	const places = Math.max(fractionA.length, fractionB.length);
	const fractional = fractionA.padEnd(places, '0').localeCompare(fractionB.padEnd(places, '0'));
	return (negative ? -1 : 1) * (order || fractional);
}
