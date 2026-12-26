import { api, ApiError, unwrap, type Schemas } from '$lib/api/client';
import { withBook, type Asset, type Failed, type Fetch, type Ready } from '$lib/books/book';
import { addDays, daysBetween, isDay, monthsBefore } from '$lib/days';
import { formatRecentDate } from '$lib/format';
import { today } from '$lib/input';
import type { SelectGroup, SelectOption } from '$lib/ui';
import { loadAccounts, type Account } from '../accounts/data';
import { placeName } from '../budgets/data';

export type Change = Schemas['ChangesOut'];
export type Reason = Schemas['ReasonOut'];
export type PriceReason = Schemas['PriceReasonOut'];
export type Day = Schemas['DayOut'];
export type Later = Schemas['LaterOut'];

/** What the address says. Anything that's missing is the usual: the last two days, all accounts. */
export interface Asked {
	since: string | null;
	until: string | null;
	of: string | null;
}

export interface ChangesData {
	since: string;
	until: string;
	/** An account, or null for the net worth. */
	of: string | null;
	change: Change;
	/** Each day of the line, the latest first. */
	days: Day[];
	main: string;
	assets: Asset[];
	accounts: Account[];
}

export type ChangesPage =
	| Ready<ChangesData>
	| { state: 'no-main'; problem: string | null }
	| (Failed & {
			/** The address asks for something that there isn't, so trying again is no use. */
			isNothing?: boolean;
	  });

/** The most days that the backend answers for at once. */
const MOST_DAYS = 370;

const NO_DAYS = 'The address asks for days that nothing can have changed between.';

export async function loadChangesPage(asked: Asked, fetch?: Fetch): Promise<ChangesPage> {
	const until = asked.until ?? today();
	const isReal = isDay(until) && (asked.since === null || isDay(asked.since));
	const since = isReal ? (asked.since ?? addDays(until, -2)) : '';
	const { of } = asked;
	return withBook<ChangesPage>(fetch, async (loading) => {
		const { main, assets, problem } = await loading;
		if (main === null) {
			return { state: 'no-main', problem };
		}
		if (!isReal || since >= until) {
			return { state: 'failed', problem, reason: NO_DAYS, isNothing: true };
		}
		const account = of ?? undefined;
		const line = lineOf(since, until);
		try {
			const [{ accounts }, change, { days }] = await Promise.all([
				loadAccounts(fetch),
				unwrap(
					api.GET('/api/changes', { params: { query: { from: since, to: until, account } }, fetch })
				),
				unwrap(api.GET('/api/changes/days', { params: { query: { ...line, account } }, fetch }))
			]);
			return { state: 'ready', problem, since, until, of, change, days, main, assets, accounts };
		} catch (err) {
			if (err instanceof ApiError && err.status === 422) {
				return { state: 'failed', problem, reason: err.message, isNothing: true };
			}
			throw err;
		}
	});
}

/**
 * The days of the line: the period that's chosen, and at least a month. In the last month it's
 * always that one, so that it stays the same while someone looks at one day after another.
 */
function lineOf(since: string, until: string): { to: string; days: number } {
	const now = today();
	const to = until < now && until >= monthsBefore(now, 1) ? now : until;
	const month = monthsBefore(to, 1);
	const count = daysBetween(since < month ? since : month, to) + 1;
	return { to, days: Math.min(count, MOST_DAYS) };
}

/** What the books said at the end of a day, if that isn't what they say now. */
export function loadLater(day: string): Promise<Later | null> {
	return unwrap(api.GET('/api/changes/later', { params: { query: { day } } }));
}

/** Another day than those that the picker knows. */
export const OTHER = 'other';

const STEPS: { id: string; ago: string; before: string; from: (until: string) => string }[] = [
	{ id: '1d', ago: 'Yesterday', before: 'The day before', from: (day) => addDays(day, -1) },
	{ id: '2d', ago: '2 days ago', before: '2 days before', from: (day) => addDays(day, -2) },
	{ id: '1w', ago: 'A week ago', before: 'A week before', from: (day) => addDays(day, -7) },
	{ id: '1m', ago: 'A month ago', before: 'A month before', from: (day) => monthsBefore(day, 1) },
	{
		id: '3m',
		ago: '3 months ago',
		before: '3 months before',
		from: (day) => monthsBefore(day, 3)
	},
	{ id: '1y', ago: 'A year ago', before: 'A year before', from: (day) => monthsBefore(day, 12) }
];

export function sinceOptions(until: string): SelectOption[] {
	const isToday = until === today();
	return [
		...STEPS.map(({ id, ago, before }) => ({ value: id, label: isToday ? ago : before })),
		{ value: OTHER, label: 'Another day…' }
	];
}

/** Which choice a day is. */
export function stepOf(since: string, until: string): string {
	return STEPS.find(({ from }) => from(until) === since)?.id ?? OTHER;
}

export function dayOfStep(id: string, until: string): string | null {
	return STEPS.find((step) => step.id === id)?.from(until) ?? null;
}

/** Where to start once another last day is chosen: as long before it as now, if that's a choice. */
export function sinceFor(next: string, since: string, until: string): string {
	return dayOfStep(stepOf(since, until), next) ?? (since < next ? since : addDays(next, -2));
}

export function ofOptions(accounts: Account[]): (SelectOption | SelectGroup)[] {
	const group = (label: string, isArchived: boolean) => ({
		label,
		options: accounts
			.filter((account) => (account.closed !== null) === isArchived)
			.map(({ id }) => ({ value: id, label: placeName(id, accounts) }))
	});
	return [
		{ value: '', label: 'Net worth' },
		...[group('Accounts', false), group('Archived', true)].filter(
			({ options }) => options.length > 0
		)
	];
}

/** What it was that brought money or took it. */
export function reasonName(
	{ kind, account }: Pick<Reason, 'kind' | 'account'>,
	accounts: Account[]
) {
	return kind === 'added'
		? account.replace(/^[^:]*:[^:]*/, 'Added accounts').replaceAll(/:(?=\S)/g, ': ')
		: placeName(account, accounts);
}

/** "since Dec 24", "on Dec 24" for a single day, or "from Dec 10 to Dec 12". */
export function periodWords(since: string, until: string): string {
	if (until === today()) {
		return `since ${formatRecentDate(since)}`;
	}
	return addDays(since, 1) === until
		? `on ${formatRecentDate(until)}`
		: `from ${formatRecentDate(since)} to ${formatRecentDate(until)}`;
}
